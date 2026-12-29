# SPDX-FileCopyrightText: 2026 Mehver (https://github.com/Mehver)
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-MITNC-1.0

"""HTTP and filesystem regressions for malformed and changing inputs."""

import json
import os
import threading
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import mapping_doc, mapping_entry, save_mapping, write_file, write_rfg_zip
from remappable_file_gateway import ArchiveLimits, _api as api, resource_tree
from remappable_file_gateway import create_app
from remappable_file_gateway.auth import AuthorizationDenied, Scope
from remappable_file_gateway.catalog import scan
from remappable_file_gateway.mapping import HASH_FIELDS, load


def test_snapshot_tree_validation(library_root, data_dir, mapping_path, monkeypatch):
    app = create_app(library_root, data_dir, enable_autoindex=True, enable_webdav=True)
    calls = []
    validate = resource_tree.validate_tree

    def observe(document):
        calls.append(document)
        validate(document)

    with TestClient(app) as client:
        monkeypatch.setattr(api, "validate_tree", observe)
        monkeypatch.setattr(resource_tree, "validate_tree", observe)
        requests = [("GET", "/res/", 200), ("HEAD", "/res/", 200),
                    ("PROPFIND", "/res/", 207), ("GET", "/api/v1/meta/map", 200)]
        for method, path, status in requests:
            calls.clear()
            assert client.request(method, path, headers={"Depth": "0"}).status_code == status
            assert len(calls) == 1

        invalid = mapping_doc(mapping_entry("a", "x"), mapping_entry("a/b", "y"))
        with pytest.raises(ValueError):
            resource_tree.ResourceView(invalid, {}, tree=True)
        save_mapping(mapping_path, invalid)
        for method, path, _ in requests:
            assert client.request(method, path, headers={"Depth": "0"}).status_code == 503


@pytest.mark.parametrize("error, detail", [(api.HashError, "failed"), (RuntimeError, "hash computation failed")])
def test_hash_failure_returns_capacity(library_root, data_dir, monkeypatch, error, detail):
    write_file(library_root, "a", b"abc")
    app = create_app(library_root, data_dir)

    def fail(*args):
        raise error("failed")

    monkeypatch.setattr(api, "compute_hash", fail)
    with TestClient(app) as client:
        reply = client.post("/api/v1/hashes", json={"local_path": "a", "algorithm": "sha256"})
        assert reply.status_code == 200
        body = reply.json()
        assert body["status"] == "failed" and body["value"] is None
        assert body["error"] == {"code": "hash_failed", "message": detail, "retryable": True}
        capacity = app.state.hash_capacity
        acquired = sum(capacity.acquire(blocking=False) for _ in range(5))
        for _ in range(acquired):
            capacity.release()
        assert acquired == 4


@pytest.mark.parametrize("failure", ["open", "read", "eof"])
@pytest.mark.parametrize("enhanced", [False, True])
def test_zip_skip_cleanup(library_root, data_dir, mapping_path, monkeypatch, failure, enhanced):
    write_rfg_zip(library_root, "pack.rfg.zip", {"a": b"abcd"})
    save_mapping(mapping_path, mapping_doc(mapping_entry("a", "pack.rfg.zip!/a")))
    app = create_app(library_root, data_dir, enhanced_http=enhanced)
    original = zipfile.ZipFile.open
    handles = []
    reads = []

    def skip(size):
        reads.append(size)
        if failure == "read":
            raise OSError
        return b""

    def opening(archive, name):
        handles.extend([archive, archive.fp])
        if failure == "open":
            raise OSError
        member = original(archive, name)
        handles.append(member)
        monkeypatch.setattr(member, "read", skip)
        return member

    with TestClient(app) as client:
        monkeypatch.setattr(zipfile.ZipFile, "open", opening)
        reply = client.get("/res/a", headers={"Range": "bytes=2-3"})
        assert reply.status_code == 503
        assert reply.headers.get("cache-control") == ("no-store" if enhanced else None)
        assert reads == ([] if failure == "open" else [2])
        assert handles[0].fp is None and all(handle.closed for handle in handles[1:])


@pytest.mark.parametrize("tree_enabled", [False, True])
def test_bad_utf8_zip_does_not_hide_ordinary_files(library_root, data_dir, tree_enabled):
    archive = write_rfg_zip(library_root, "bad.rfg.zip", {"x": b"data"})
    payload = bytearray(archive.read_bytes())
    central = payload.index(b"PK\x01\x02")
    payload[central + 9] |= 0x08  # High byte of the UTF-8 flag.
    payload[central + 46] = 0xFF  # First central-directory filename byte.
    archive.write_bytes(payload)
    write_file(library_root, "good.txt", b"ok")
    snapshot = scan(library_root)
    assert snapshot.issues == ("unreadable ZIP archive",)
    assert list(snapshot.sources) == ["good.txt"] and not snapshot.rejections
    with TestClient(create_app(library_root, data_dir, enable_autoindex=tree_enabled)) as client:
        result = client.get("/api/v1/meta/local")
        assert result.status_code == 200
        assert result.json() == {"local_files": [{"local_path": "good.txt", "size_bytes": 2}]}


@pytest.mark.skipif(os.name != "posix", reason="POSIX byte filenames required")
def test_catalog_ignores_non_utf8_local_name(library_root, data_dir):
    raw_name = b"bad-\xff"
    if not any(0xD800 <= ord(c) <= 0xDFFF for c in os.fsdecode(raw_name)):
        pytest.skip("host filesystem encoding decodes the test filename")
    with open(os.fsencode(library_root) + b"/" + raw_name, "wb") as stream:
        stream.write(b"data")
    assert scan(library_root).issues == ("unsafe local file",)
    with TestClient(create_app(library_root, data_dir)) as client:
        assert client.get("/api/v1/meta/local").json() == {"local_files": []}


@pytest.mark.parametrize("stale", [False, True])
def test_collection_checks_rejections_once_per_archive(library_root, data_dir, mapping_path, monkeypatch, stale):
    archive = write_rfg_zip(library_root, "pack.rfg.zip", {"a": b"ab", "b": b"abc"})
    save_mapping(mapping_path, mapping_doc(*(mapping_entry(name, f"pack.rfg.zip!/{name}") for name in ("a", "b"))))
    calls = []
    verify = resource_tree.verify_rejection

    def observe(root, rejection):
        calls.append(rejection.identity)
        return verify(root, rejection)

    monkeypatch.setattr(resource_tree, "verify_rejection", observe)
    with TestClient(create_app(library_root, data_dir, enable_autoindex=True, enable_webdav=True,
                               archive_limits=ArchiveLimits(max_member_bytes=1))) as client:
        if stale:
            archive.unlink()
        html = client.get("/res/")
        assert html.status_code == 200 and html.text.count("unavailable" if stale else "forbidden") == 2
        assert len(calls) == 1
        dav = client.request("PROPFIND", "/res/", headers={"Depth": "1"})
        assert dav.status_code == 207 and dav.text.count("503 Service Unavailable" if stale else "403 Forbidden") == 2
        assert len(calls) == 2 and calls[0] == calls[1]


def test_dav_sync_work_runs_off_event_loop(library_root, data_dir, mapping_path, monkeypatch):
    write_rfg_zip(library_root, "pack.rfg.zip", {"a": b"ab"})
    save_mapping(mapping_path, mapping_doc(mapping_entry("a", "pack.rfg.zip!/a")))
    threads = {}
    deny = False

    class Authorizer:
        def authorize(self, request, scope):
            if scope == Scope.RESOURCE_LIST:
                threads["list auth"] = threading.get_ident()
                if deny:
                    raise AuthorizationDenied("listing denied")
            return True

    def observe(name, function):
        def wrapper(*args, **kwargs):
            threads[name] = threading.get_ident()
            return function(*args, **kwargs)
        return wrapper

    app = create_app(library_root, data_dir, enable_webdav=True, authorizer=Authorizer(),
                     archive_limits=ArchiveLimits(max_member_bytes=1))
    monkeypatch.setattr(api, "load", observe("load", api.load))
    monkeypatch.setattr(api, "ResourceView", observe("view", api.ResourceView))
    monkeypatch.setattr(resource_tree, "verify_rejection", observe("verify", resource_tree.verify_rejection))

    @app.middleware("http")
    async def record_loop(request, call_next):
        threads["loop"] = threading.get_ident()
        return await call_next(request)

    with TestClient(app) as client:
        def properties():
            return client.request("PROPFIND", "/res/", headers={"Depth": "1"},
                                  content=b'<propfind xmlns="DAV:"><allprop/></propfind>')
        reply = properties()
        assert reply.status_code == 207 and "archive-policy-denied" in reply.text
        assert set(threads) == {"list auth", "load", "view", "verify", "loop"}
        assert all(thread != threads["loop"] for name, thread in threads.items() if name != "loop")
        threads.clear()
        deny = True
        reply = properties()
        assert reply.status_code == 403 and reply.json() == {"detail": "listing denied"}
        assert "verify" not in threads and reply.headers["cache-control"] == "no-store"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFO support required")
@pytest.mark.parametrize("kind,method", [(kind, method) for kind in ("ordinary", "archive", "refusal")
                                        for method in ("GET", "HEAD", "hash")]
                         + [("refusal", "PROPFIND"), ("archive", "scan")])
def test_source_open_does_not_wait_on_fifo(library_root, data_dir, mapping_path, monkeypatch, kind, method):
    if kind == "ordinary":
        path = write_file(library_root, "leaf", b"ab")
        local_path = "leaf"
    else:
        path = write_rfg_zip(library_root, "pack.rfg.zip", {"a": b"ab"})
        local_path = "pack.rfg.zip!/a"
    save_mapping(mapping_path, mapping_doc(mapping_entry("file", local_path)))
    limits = ArchiveLimits(max_member_bytes=1) if kind == "refusal" else None
    with TestClient(create_app(library_root, data_dir, enable_webdav=True, archive_limits=limits)) as client:
        original_open = os.open
        swapped = False

        def swap_at_open(filename, flags, *args, **kwargs):
            nonlocal swapped
            if Path(filename) == path and not swapped:
                # Fail early on a regression instead of attempting a blocking open.
                assert flags & os.O_NONBLOCK
                path.unlink()
                os.mkfifo(path)
                swapped = True
            return original_open(filename, flags, *args, **kwargs)

        monkeypatch.setattr(os, "open", swap_at_open)
        if method == "hash":
            result = client.post("/api/v1/hashes", json={"local_path": local_path, "algorithm": "sha256"})
            assert result.status_code == 200 and result.json()["code"] == "source_stale"
        elif method == "scan":
            result = client.get("/api/v1/meta/local")
            assert result.status_code == 200 and result.json() == {"local_files": []}
        else:
            result = client.request(method, "/res/file", headers={"Depth": "0"})
            if method == "PROPFIND":
                assert result.status_code == 207 and "503 Service Unavailable" in result.text
                assert "archive-policy-denied" not in result.text
            else:
                assert result.status_code == 503
        assert swapped


@pytest.mark.parametrize("failure_at", ["lstat", "read_text"])
def test_mapping_io_failure_is_unavailable(library_root, data_dir, mapping_path, monkeypatch, failure_at):
    save_mapping(mapping_path, mapping_doc())
    original = getattr(Path, failure_at)

    def fail_mapping_probe(path, *args, **kwargs):
        if path == mapping_path:
            raise PermissionError("mapping is inaccessible")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, failure_at, fail_mapping_probe)
    with pytest.raises(ValueError, match="mapping file is invalid"):
        load(mapping_path)
    with TestClient(create_app(library_root, data_dir)) as client:
        result = client.get("/api/v1/meta/map")
        assert result.status_code == 503 and result.json() == {"detail": "mapping file is invalid"}


@pytest.mark.parametrize("field", ["virtual_path", "local_path", *HASH_FIELDS])
def test_mapping_rejects_unpaired_surrogates(library_root, data_dir, mapping_path, field):
    entry = mapping_entry("file", "leaf")
    entry[field] = "\ud800"
    payload = json.dumps(mapping_doc(entry)).encode("ascii")
    mapping_path.parent.mkdir()
    mapping_path.write_bytes(payload)
    with pytest.raises(ValueError, match="mapping file is invalid"):
        load(mapping_path)
    with TestClient(create_app(library_root, data_dir)) as client:
        assert client.get("/api/v1/meta/map").status_code == 503
        result = client.put("/api/v1/meta/map", content=payload, headers={"Content-Type": "application/json"})
        assert result.status_code == 400 and "valid UTF-8 text" in result.json()["detail"]
    assert mapping_path.read_bytes() == payload
