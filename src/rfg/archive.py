# SPDX-FileCopyrightText: 2026 Mehver (https://github.com/Mehver)
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-MITNC-1.0

"""Immutable host-selected ZIP limits and shared metadata checks."""
from __future__ import annotations

from dataclasses import dataclass
import math
import stat
import zipfile


@dataclass(frozen=True)
class ArchiveLimits:
    """Positive resource ceilings for designated .rfg.zip archives only."""

    max_member_bytes: int = 1024**3
    max_total_bytes: int = 10 * 1024**3
    max_entries: int = 10_000
    max_compression_ratio: float = 200

    def __post_init__(self) -> None:
        for name in ("max_member_bytes", "max_total_bytes", "max_entries"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{name} must be an integer")
            if value <= 0:
                raise ValueError(f"{name} must be positive")
        ratio = self.max_compression_ratio
        if isinstance(ratio, bool) or not isinstance(ratio, (int, float)):
            raise TypeError("max_compression_ratio must be a number")
        if ratio <= 0 or (isinstance(ratio, float) and not math.isfinite(ratio)):
            raise ValueError("max_compression_ratio must be finite and positive")


DEFAULT_ARCHIVE_LIMITS = ArchiveLimits()


def resolve_limits(value: ArchiveLimits | None) -> ArchiveLimits:
    if value is None:
        return DEFAULT_ARCHIVE_LIMITS
    if not isinstance(value, ArchiveLimits):
        raise TypeError("archive_limits must be an ArchiveLimits instance or None")
    # Copy validated values into our own plain frozen object, including when a
    # host supplied a subclass. No request can replace the captured policy.
    return ArchiveLimits(value.max_member_bytes, value.max_total_bytes,
                         value.max_entries, value.max_compression_ratio)


def safe_member(name: str) -> str | None:
    if not name or "\x00" in name or "\\" in name:
        return None
    if name.startswith("/") or any(part in {"", ".", ".."} for part in name.split("/")):
        return None
    return name


def duplicate_members(infos: list[zipfile.ZipInfo]) -> set[str]:
    seen: set[str] = set()
    duplicates: set[str] = set()
    for info in infos:
        if info.filename in seen:
            duplicates.add(info.filename)
        seen.add(info.filename)
    return duplicates


def eligible_member(info: zipfile.ZipInfo, duplicates: set[str]) -> bool:
    """Structural safety is independent of every configurable ceiling."""
    return bool(safe_member(info.orig_filename) == info.filename and not info.is_dir()
                and not info.flag_bits & 1 and not stat.S_ISLNK(info.external_attr >> 16)
                and info.filename not in duplicates and info.file_size >= 0 and info.compress_size >= 0
                and not (info.file_size > 0 and info.compress_size == 0))


def archive_reason(infos: list[zipfile.ZipInfo], limits: ArchiveLimits) -> str | None:
    if len(infos) > limits.max_entries:
        return "archive_entries_exceeded"
    if sum(info.file_size for info in infos) > limits.max_total_bytes:
        return "archive_total_size_exceeded"
    return None


def member_reason(info: zipfile.ZipInfo, limits: ArchiveLimits) -> str | None:
    if info.file_size > limits.max_member_bytes:
        return "archive_member_too_large"
    if info.compress_size and info.file_size / info.compress_size > limits.max_compression_ratio:
        return "archive_compression_ratio_exceeded"
    return None


def checked_member(archive: zipfile.ZipFile, source, limits: ArchiveLimits) -> zipfile.ZipInfo:
    """Recheck a catalogued source without weakening non-policy ZIP checks."""
    infos = archive.infolist()
    info = archive.getinfo(source.member or "")
    if (not eligible_member(info, duplicate_members(infos))
            or info.filename != source.member or info.file_size != source.size or info.CRC != source.crc32
            or archive_reason(infos, limits) or member_reason(info, limits)):
        raise ValueError("archive member changed since scan")
    return info
