# SPDX-FileCopyrightText: 2026 Mehver (https://github.com/Mehver)
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-MITNC-1.0

"""Ordinary-file hashes validate and close the descriptor they consume."""

import hashlib
import os
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from conftest import small_png
from remappable_file_gateway import hashes
from remappable_file_gateway import create_app
from remappable_file_gateway.catalog import scan
from remappable_file_gateway.sources import ChangedDuringHashError, SourceStaleError


@pytest.fixture
def file_source(library_root):
    path = library_root / "sample.png"
    path.write_bytes(small_png())
    return path, scan(library_root).sources[path.name]


@pytest.mark.parametrize("algorithm", ["crc32", "md5", "sha256", "ahash"])
def test_replacement_after_path_check_is_stale(file_source, monkeypatch, algorithm):
    path, source = file_source
    replacement = path.with_suffix(".tmp")
    replacement.write_bytes(b"x" * source.size)
    os.utime(replacement, ns=(source.mtime_ns, source.mtime_ns))
    original_open = hashes.open_source
    handles = []

    def replace_before_open(candidate, *args, **kwargs):
        if candidate == path:
            replacement.replace(path)
        handle = original_open(candidate, *args, **kwargs)
        handles.append(handle)
        return handle

    monkeypatch.setattr(hashes, "open_source", replace_before_open)
    with pytest.raises(SourceStaleError):
        hashes.compute_hash(path.parent, source, algorithm)
    assert len(handles) == 1 and handles[0].closed


def test_http_checks_path_after_open_and_after_read(file_source, data_dir, monkeypatch):
    path, _ = file_source
    replacement = path.with_suffix(".tmp")
    replacement.write_bytes(b"other file")
    original_open, original_stat = hashes.open_source, Path.stat
    with TestClient(create_app(path.parent, data_dir)) as client:
        for phase, code in [("open", "source_stale"), ("read", "changed_during_hash")]:
            handles = []
            replaced = False

            def observe_open(candidate, *args, **kwargs):
                nonlocal replaced
                handle = original_open(candidate, *args, **kwargs)
                if candidate == path:
                    handles.append(handle)
                    read = handle.read

                    def observe_read(size):
                        nonlocal replaced
                        replaced = True
                        return read(size)

                    if phase == "open":
                        replaced = True
                    else:
                        handle.read = observe_read
                return handle

            def observe_stat(candidate, *args, **kwargs):
                # Model a path rename without needing to rename an open file on Windows.
                return original_stat(replacement if replaced and candidate == path else candidate,
                                     *args, **kwargs)

            with monkeypatch.context() as patch:
                patch.setattr(hashes, "open_source", observe_open)
                patch.setattr(Path, "stat", observe_stat)
                response = client.post("/api/v1/hashes", json={"local_path": path.name, "algorithm": "md5"})
            assert response.status_code == 200
            result = response.json()
            assert result["status"] == "failed" and result["code"] == code
            assert result["error"]["retryable"] is True
            assert len(handles) == 1 and handles[0].closed


@pytest.mark.parametrize("change", ["append", "restored_path"])
def test_descriptor_is_rechecked_after_streaming(file_source, monkeypatch, change):
    path, source = file_source
    original_open, original_fstat = hashes.open_source, os.fstat
    handles = []
    read_started = False

    def observe_open(candidate, *args, **kwargs):
        handle = original_open(candidate, *args, **kwargs)
        if candidate == path:
            handles.append(handle)
            read = handle.read

            def change_during_read(size):
                nonlocal read_started
                chunk = read(size)
                if not read_started:
                    read_started = True
                    if change == "append":
                        with path.open("ab") as output:
                            output.write(b"more data")
                return chunk

            handle.read = change_during_read
        return handle

    def observe_fstat(fd):
        result = original_fstat(fd)
        if change == "restored_path" and read_started and fd == handles[0].fileno():
            # Model filesystems where moving the original away and back during
            # the read changes ctime, but both endpoint path checks still match.
            fields = ("st_mode", "st_size", "st_mtime_ns", "st_dev", "st_ino")
            return SimpleNamespace(**{key: getattr(result, key) for key in fields},
                                   st_ctime_ns=result.st_ctime_ns + 1)
        return result

    monkeypatch.setattr(hashes, "open_source", observe_open)
    monkeypatch.setattr(os, "fstat", observe_fstat)
    with pytest.raises(ChangedDuringHashError):
        hashes.compute_hash(path.parent, source, "sha256")
    assert len(handles) == 1 and handles[0].closed


def test_ordinary_hash_values(file_source):
    import imagehash
    from PIL import Image

    path, source = file_source
    data = path.read_bytes()
    with Image.open(path) as image:
        expected = str(imagehash.average_hash(image))
    for algorithm, value in {
        "crc32": f"{zlib.crc32(data):08x}",
        "md5": hashlib.md5(data).hexdigest(),
        "sha256": hashlib.sha256(data).hexdigest(),
        "ahash": expected,
    }.items():
        assert hashes.compute_hash(path.parent, source, algorithm) == (value, "computed")


@pytest.mark.parametrize("failure", ["read", "close_generator", "consume"])
def test_ordinary_file_handle_cleanup(file_source, monkeypatch, failure):
    path, source = file_source
    original_open = hashes.open_source
    handles = []

    def fail(*args):
        raise OSError("test I/O failure")

    def observe_open(candidate, *args, **kwargs):
        handle = original_open(candidate, *args, **kwargs)
        if candidate == path:
            handles.append(handle)
            if failure == "read":
                handle.read = fail
        return handle

    monkeypatch.setattr(hashes, "open_source", observe_open)
    chunks = hashes._chunks(path.parent, source)
    if failure == "read":
        with pytest.raises(OSError, match="test I/O failure"):
            next(chunks)
    elif failure == "close_generator":
        assert next(chunks)
        chunks.close()
    else:
        # Keep a reference so garbage collection cannot mask missing cleanup.
        monkeypatch.setattr(hashes, "_chunks", lambda *args: chunks)
        monkeypatch.setattr(zlib, "crc32", fail)
        with pytest.raises(OSError, match="test I/O failure"):
            hashes.compute_hash(path.parent, source, "crc32")
    assert len(handles) == 1 and handles[0].closed
