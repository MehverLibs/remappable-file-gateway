# SPDX-FileCopyrightText: 2026 Mehver (https://github.com/Mehver)
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-MITNC-1.0

"""Safe, ephemeral scanning of ordinary files and `.rfg.zip` members."""
from __future__ import annotations

import os
import stat
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from ._fileio import open_source
from .archive import (ArchiveLimits, DEFAULT_ARCHIVE_LIMITS, archive_reason, duplicate_members,
                      eligible_member, member_reason, resolve_limits, safe_member as _safe_member)

ZIP_SUFFIX = ".rfg.zip"
# Bound the added member-header probes independently of host-selected ceilings.
# This does not bound ZipFile's existing central-directory parsing work.
_MAX_REFUSAL_PROBES = 10_000
# Compatibility exports of the default limits. The scanner reads ArchiveLimits,
# not these names, so rebinding them does not change scan behavior.
MAX_ZIP_MEMBER_BYTES = DEFAULT_ARCHIVE_LIMITS.max_member_bytes
MAX_ZIP_RATIO = DEFAULT_ARCHIVE_LIMITS.max_compression_ratio
MAX_ZIP_ENTRIES = DEFAULT_ARCHIVE_LIMITS.max_entries
MAX_ZIP_TOTAL_BYTES = DEFAULT_ARCHIVE_LIMITS.max_total_bytes


@dataclass(frozen=True)
class Source:
    logical_path: str
    relative_path: str
    member: str | None
    filename: str
    size: int
    mtime_ns: int
    device: int
    inode: int
    crc32: int | None = None
    physical_size: int | None = None


@dataclass(frozen=True)
class ArchiveIdentity:
    relative_path: str
    physical_size: int
    mtime_ns: int
    device: int
    inode: int


@dataclass(frozen=True)
class ArchiveRejection:
    identity: ArchiveIdentity
    reason: str


@dataclass(frozen=True)
class CatalogSnapshot:
    sources: dict[str, Source]
    issues: tuple[str, ...] = ()
    rejections: dict[str, ArchiveRejection] = field(default_factory=dict)


def _identity(st: os.stat_result) -> tuple[int, int]:
    # Windows inode/device values are not stable enough across normal file access.
    return (0, 0) if os.name == "nt" else (st.st_dev, st.st_ino)


def scan(root: Path, *, archive_limits: ArchiveLimits | None = None) -> CatalogSnapshot:
    """Return only safe logical leaves. Problems are deliberately non-fatal."""
    limits = resolve_limits(archive_limits)
    sources: dict[str, Source] = {}
    rejections: dict[str, ArchiveRejection] = {}
    issues: list[str] = []
    for base, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not (Path(base) / d).is_symlink())
        for name in sorted(names):
            path = Path(base) / name
            try:
                if path.is_symlink() or not path.is_file():
                    continue
                st = path.stat()
                relative = path.relative_to(root).as_posix()
            except OSError:
                issues.append("unreadable local file")
                continue
            try:
                relative.encode("utf-8")  # POSIX can expose undecodable names via surrogateescape.
            except UnicodeEncodeError:
                issues.append("unsafe local file")
                continue
            if _safe_member(relative) is None:
                issues.append("unsafe local file")
                continue
            device, inode = _identity(st)
            if not name.lower().endswith(ZIP_SUFFIX):
                sources[relative] = Source(relative, relative, None, name, st.st_size, st.st_mtime_ns, device, inode)
                continue
            try:
                identity = ArchiveIdentity(relative, st.st_size, st.st_mtime_ns, device, inode)
                accepted: dict[str, Source] = {}
                rejected: dict[str, ArchiveRejection] = {}
                with open_source(path) as handle:
                    def unchanged(current: os.stat_result) -> bool:
                        return (stat.S_ISREG(current.st_mode)
                                and (current.st_size, current.st_mtime_ns, *_identity(current))
                                == (identity.physical_size, identity.mtime_ns, identity.device, identity.inode))
                    if not unchanged(os.fstat(handle.fileno())):
                        issues.append("ZIP archive changed during scan")
                        continue
                    with zipfile.ZipFile(handle) as archive:
                        infos = archive.infolist()
                        reason = archive_reason(infos, limits)
                        if reason == "archive_entries_exceeded":
                            issues.append("ZIP archive has too many entries")
                        elif reason == "archive_total_size_exceeded":
                            issues.append("ZIP archive decompressed size exceeds limit")
                        duplicates = duplicate_members(infos)
                        archive_rejection = ArchiveRejection(identity, reason) if reason else None
                        probe_attempts = 0
                        probe_budget_reported = False
                        for info in infos:
                            if not eligible_member(info, duplicates):
                                issues.append("unsafe ZIP entry")
                                continue
                            member = info.filename
                            logical = f"{relative}!/{member}"
                            entry_reason = member_reason(info, limits)
                            if archive_rejection or entry_reason:
                                if probe_attempts >= _MAX_REFUSAL_PROBES:
                                    if not probe_budget_reported:
                                        issues.append("ZIP refusal probe budget exhausted")
                                        probe_budget_reported = True
                                    continue
                                # A metadata ceiling alone is not enough evidence
                                # for 403: local-header/read preparation may fail.
                                # Probe this same container without reading payload.
                                probe_attempts += 1
                                try:
                                    with archive.open(info):
                                        pass
                                except (OSError, zipfile.BadZipFile, RuntimeError,
                                        NotImplementedError, ValueError, EOFError):
                                    issues.append("unreadable ZIP entry")
                                    continue
                                rejected[logical] = archive_rejection or ArchiveRejection(identity, entry_reason)
                            else:
                                accepted[logical] = Source(logical, relative, member, member.rsplit("/", 1)[-1],
                                                          info.file_size, st.st_mtime_ns, device, inode, info.CRC, st.st_size)
                        if rejected:
                            issues.append("ZIP entry exceeds archive policy")
                    if path.is_symlink() or not unchanged(os.fstat(handle.fileno())) or not unchanged(path.stat()):
                        issues.append("ZIP archive changed during scan")
                        continue
                for logical, source in accepted.items():
                    if logical not in sources or sources[logical].member is not None:
                        sources[logical] = source
                rejections.update(rejected)
            except (OSError, zipfile.BadZipFile, zipfile.LargeZipFile, UnicodeDecodeError):
                issues.append("unreadable ZIP archive")
    # An ordinary file may legitimately have a name containing !/. Its available
    # source takes precedence over a logical ZIP refusal with the same key.
    for logical in sources:
        rejections.pop(logical, None)
    return CatalogSnapshot(dict(sorted(sources.items())), tuple(issues), dict(sorted(rejections.items())))
