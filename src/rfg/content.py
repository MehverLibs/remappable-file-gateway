# SPDX-FileCopyrightText: 2026 Mehver (https://github.com/Mehver)
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-MITNC-1.0

"""Mapped resource delivery without buffering ordinary files in memory.

Source files and ZIP members are opened *before* response headers are built so
that a preparation failure reliably produces HTTP 503 without partial status or
body headers. The response owns opened handles and closes them in its ASGI
``finally``, even when sending headers fails before the generator starts.
"""
from __future__ import annotations

import hashlib
import mimetypes
import os
import re
import stat
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from ._fileio import open_source
from .archive import ArchiveLimits, DEFAULT_ARCHIVE_LIMITS, checked_member
from .catalog import Source, _identity
from .sources import SourceStaleError
from .resource_tree import ResourceView


class _PreparedStreamingResponse(StreamingResponse):
    """Own prepared source handles independently of generator iteration."""

    def __init__(self, iterator: Iterator[bytes], *, handles: tuple, **kwargs):
        self._handles = handles
        try:
            super().__init__(iterator, **kwargs)
        except BaseException:
            self._close_handles()
            raise

    def _close_handles(self) -> None:
        for handle in self._handles:
            try:
                handle.close()
            except Exception:
                # Attempt every close even if another source handle fails.
                pass

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._close_handles()


def _etag(entry: dict, source: Source) -> str:
    facts = "|".join((entry["virtual_path"], entry["local_path"], str(source.size), str(source.mtime_ns),
                       str(source.device), str(source.inode), str(source.crc32)))
    return '"' + hashlib.sha256(facts.encode()).hexdigest() + '"'


def _range(value: str | None, total: int) -> tuple[int, int] | None:
    if not value:
        return None
    if total == 0:
        raise ValueError
    if not value.startswith("bytes=") or "," in value:
        raise ValueError
    begin, end = value[6:].split("-", 1)
    if not begin and not end:
        raise ValueError
    if begin:
        start = int(begin)
        stop = int(end) if end else total - 1
    else:
        suffix = int(end)
        if suffix <= 0:
            raise ValueError
        start, stop = max(0, total - suffix), total - 1
    if start < 0 or start >= total or stop < start:
        raise ValueError
    return start, min(stop, total - 1)


def _prepare_ordinary(root: Path, source: Source, start: int) -> BinaryIO:
    """Open, validate (fstat), and seek an ordinary file.  Returns an open handle.

    The caller must arrange for the handle to be closed.  If validation or seek
    fails the handle is already closed before the exception propagates.
    """
    path = root / source.relative_path
    # Security containment check (same policy as _verify).
    try:
        if path.is_symlink() or not path.is_file():
            raise SourceStaleError("source is unavailable")
        path.resolve(strict=True).relative_to(root.resolve(strict=True))
    except (OSError, ValueError) as error:
        raise SourceStaleError("source is unavailable") from error

    handle = open_source(path)
    try:
        st = os.fstat(handle.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise SourceStaleError("source is unavailable")
        device, inode = _identity(st)
        if (st.st_size, st.st_mtime_ns, device, inode) != (
            source.size,
            source.mtime_ns,
            source.device,
            source.inode,
        ):
            raise SourceStaleError("source changed since scan")
        handle.seek(start)
    except BaseException:
        handle.close()
        raise
    return handle


def _prepare_archive(root: Path, source: Source, start: int,
                     archive_limits: ArchiveLimits = DEFAULT_ARCHIVE_LIMITS) -> tuple[zipfile.ZipFile, BinaryIO, BinaryIO]:
    """Open archive, fstat fd against source, validate member, skip to *start*.

    Returns (archive, member, archive_handle).  All handles must be closed by the
    caller.  ``ZipFile`` uses the validated file object rather than reopening the
    path, so a replacement between validation and ZIP parsing cannot be served.
    The archive file is opened for fd-based identity validation before the
    ZipFile handle is created, matching the same portable identity policy
    used for ordinary files.  All resources are closed on every preparation
    error path.
    """
    path = root / source.relative_path
    # Security containment check (same policy as _prepare_ordinary).
    try:
        if path.is_symlink() or not path.is_file():
            raise SourceStaleError("source is unavailable")
        path.resolve(strict=True).relative_to(root.resolve(strict=True))
    except (OSError, ValueError) as error:
        raise SourceStaleError("source is unavailable") from error

    # Open the archive file for fd-based identity validation.
    archive_handle = open_source(path)
    try:
        st = os.fstat(archive_handle.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise SourceStaleError("source is unavailable")
        device, inode = _identity(st)
        expected_size = source.physical_size
        if (st.st_size, st.st_mtime_ns, device, inode) != (
            expected_size,
            source.mtime_ns,
            source.device,
            source.inode,
        ):
            raise SourceStaleError("source changed since scan")
    except BaseException:
        archive_handle.close()
        raise

    archive = None
    member = None
    try:
        archive = zipfile.ZipFile(archive_handle)
        try:
            try:
                checked_member(archive, source, archive_limits)
            except ValueError as error:
                raise SourceStaleError("archive member changed since scan") from error
            member = archive.open(source.member or "")
            # Skip to the requested range start.
            remaining_skip = start
            while remaining_skip:
                chunk = member.read(min(1024 * 1024, remaining_skip))
                if not chunk:
                    raise SourceStaleError("archive member ended during delivery")
                remaining_skip -= len(chunk)
        except BaseException:
            if member is not None:
                try:
                    member.close()
                except Exception:
                    pass
            raise
    except BaseException:
        if archive is not None:
            try:
                archive.close()
            except Exception:
                pass
        archive_handle.close()
        raise

    return archive, member, archive_handle


def _ordinary(handle: BinaryIO, count: int) -> Iterator[bytes]:
    """Yield *count* bytes from an already-opened, already-seeked file handle.

    The handle is closed in ``finally`` regardless of how the generator exits.
    """
    try:
        remaining = count
        while remaining:
            chunk = handle.read(min(1024 * 1024, remaining))
            if not chunk:
                raise SourceStaleError("source ended during delivery")
            remaining -= len(chunk)
            yield chunk
    finally:
        handle.close()


def _archive(
    archive: zipfile.ZipFile, member: BinaryIO, archive_handle: BinaryIO, count: int
) -> Iterator[bytes]:
    """Yield *count* bytes from an already-opened archive member.

    Both the member and the archive are closed in ``finally``.
    """
    try:
        remaining = count
        while remaining:
            chunk = member.read(min(1024 * 1024, remaining))
            if not chunk:
                raise SourceStaleError("archive member ended during delivery")
            remaining -= len(chunk)
            yield chunk
    finally:
        # Best-effort close of member then archive.
        try:
            member.close()
        except Exception:
            pass
        try:
            archive.close()
        except Exception:
            pass
        try:
            archive_handle.close()
        except Exception:
            pass


def _none_match(value: str | None, etag: str) -> bool:
    if value is None:
        return False
    if value.strip() == "*":
        return True
    tag = r'(?:W/)?"[\x21\x23-\x7e\x80-\xff]*"'
    # HTTP list syntax tolerates empty members, but not malformed entity tags.
    if not re.fullmatch(r"[ \t]*(?:" + tag + r")?(?:[ \t]*,[ \t]*(?:" + tag + r")?)*[ \t]*", value):
        return False
    return any(match.group().removeprefix("W/") == etag for match in re.finditer(tag, value))


def _disposition(virtual_path: str) -> str:
    name = virtual_path.rsplit("/", 1)[-1]
    name = "".join(c if ord(c) >= 32 and ord(c) != 127 and not 0xD800 <= ord(c) <= 0xDFFF else "_" for c in name)
    fallback = "".join(c if 32 <= ord(c) < 127 and c not in '\\"' else "_" for c in name) or "download"
    return f'attachment; filename="{fallback}"; filename*=UTF-8\'\'{quote(name, safe="")}'


def response(request: Request, virtual_path: str, view: ResourceView, root: Path,
             *, enhanced_http: bool = False, cache_policy: str = "no-cache", cache_max_age: int = 300,
              force_download: bool = False, no_store_failures: bool = False,
              archive_limits: ArchiveLimits = DEFAULT_ARCHIVE_LIMITS) -> Response:
    configured = enhanced_http or cache_policy != "no-cache" or force_download or no_store_failures
    failure_headers = {"Cache-Control": "no-store"} if configured else {}
    node = view.resolve(virtual_path)
    if node is None or node.collection:
        return Response(status_code=404, headers=failure_headers)
    entry, source = node.entry, node.source
    if source is None:
        if view.policy_denied(node):
            headers = {"Cache-Control": "no-store"}
            if request.method == "HEAD":
                return Response(status_code=403, headers=headers)
            return JSONResponse({"error": {"code": "archive_policy_denied"}}, status_code=403, headers=headers)
        return Response(status_code=503, headers=failure_headers)
    total = source.size
    etag = _etag(entry, source)
    headers = {"Accept-Ranges": "bytes", "ETag": etag, "Cache-Control": "no-cache",
               "X-Content-Type-Options": "nosniff", "Content-Type": mimetypes.guess_type(virtual_path)[0] or "application/octet-stream"}
    headers["Cache-Control"] = f"public, max-age={cache_max_age}" if cache_policy == "public" else cache_policy
    if force_download:
        headers["Content-Disposition"] = _disposition(virtual_path)
    none_match = ",".join(request.headers.getlist("if-none-match")) if enhanced_http else request.headers.get("if-none-match")
    if (_none_match(none_match, etag) if enhanced_http else none_match == etag):
        return Response(status_code=304, headers=headers)
    range_header = request.headers.get("range")
    if enhanced_http:
        if_range = request.headers.getlist("if-range")
        if request.method == "HEAD" or (if_range and (len(if_range) != 1 or if_range[0].strip(" \t") != etag)):
            range_header = None
    try:
        selected = _range(range_header, total)
    except (ValueError, OverflowError):
        headers["Content-Range"] = f"bytes */{total}"
        if configured:
            headers["Cache-Control"] = "no-store"
            headers.pop("Content-Disposition", None)
        return Response(status_code=416, headers=headers)
    start, end = selected if selected else (0, max(0, total - 1))
    count, status = (end - start + 1 if total else 0), 206 if selected else 200
    headers["Content-Length"] = str(count)
    if selected:
        headers["Content-Range"] = f"bytes {start}-{end}/{total}"
    if request.method == "HEAD":
        # Match GET's pre-response source validation without streaming a body.
        try:
            if source.member:
                archive, member, archive_handle = _prepare_archive(root, source, start, archive_limits)
                try:
                    member.close()
                finally:
                    try:
                        archive.close()
                    finally:
                        archive_handle.close()
            else:
                _prepare_ordinary(root, source, start).close()
        except SourceStaleError:
            return Response(status_code=503, headers=failure_headers)
        except Exception:
            return Response(status_code=503, headers=failure_headers)
        return Response(status_code=status, headers=headers)

    # Open and validate the source *before* building StreamingResponse so that
    # any preparation failure reliably returns 503 instead of a started stream.
    try:
        if source.member:
            archive, member, archive_handle = _prepare_archive(root, source, start, archive_limits)
            iterator = _archive(archive, member, archive_handle, count)
            handles = (member, archive, archive_handle)
        else:
            handle = _prepare_ordinary(root, source, start)
            iterator = _ordinary(handle, count)
            handles = (handle,)
    except SourceStaleError:
        return Response(status_code=503, headers=failure_headers)
    except Exception:
        return Response(status_code=503, headers=failure_headers)

    return _PreparedStreamingResponse(iterator, handles=handles, status_code=status, headers=headers)
