# SPDX-FileCopyrightText: 2026 Mehver (https://github.com/Mehver)
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-MITNC-1.0

"""Tree-mode validation must not tighten the default mapping format."""
import pytest
from fastapi.testclient import TestClient

from conftest import mapping_doc, mapping_entry, save_mapping
from remappable_file_gateway import create_app
from remappable_file_gateway.resource_tree import validate_tree


@pytest.mark.parametrize("paths", [("a", "a/b"), ("a/b", "a"), ("x/a/b", "x/a")])
def test_prefix_conflict_has_entries_and_paths(paths):
    with pytest.raises(ValueError) as error:
        validate_tree(mapping_doc(*(mapping_entry(path, str(i)) for i, path in enumerate(paths))))
    assert "entries[0]" in str(error.value) and "entries[1]" in str(error.value)
    assert all(repr(path) in str(error.value) for path in paths)


@pytest.mark.parametrize("path", ["a\x01b", "a\ud800b", "a\ufffeb"])
def test_unrepresentable_xml_path_rejected(path):
    with pytest.raises(ValueError, match=r"entries\[0\]"):
        validate_tree(mapping_doc(mapping_entry(path, "source")))


def test_ghosts_and_similar_prefixes_are_valid():
    validate_tree(mapping_doc(mapping_entry("a/b", "missing"), mapping_entry("ab", "absent")))


def test_disabled_mode_retains_collisions_and_recovery(library_root, data_dir, mapping_path):
    conflict = mapping_doc(mapping_entry("a", "one"), mapping_entry("a/b", "two"))
    save_mapping(mapping_path, conflict)
    with TestClient(create_app(library_root, data_dir)) as client:
        assert client.get("/api/v1/meta/map").json() == conflict
        assert client.put("/api/v1/meta/map", json=conflict).status_code == 200
        mapping_path.write_text("broken")
        assert client.put("/api/v1/meta/map", json=conflict, headers={"If-Match": "anything"}).status_code == 200


def test_validation_before_scan_and_write(library_root, data_dir, mapping_path, monkeypatch):
    save_mapping(mapping_path, mapping_doc(mapping_entry("a", "one"), mapping_entry("a/b", "two")))
    monkeypatch.setattr("remappable_file_gateway._api.scan", lambda _: pytest.fail("must validate before scanning"))
    with pytest.raises(ValueError, match="conflicts"):
        create_app(library_root, data_dir, enable_webdav=True)


def test_external_invalid_mapping_blocks_all_views(library_root, data_dir, mapping_path):
    app = create_app(library_root, data_dir, enable_autoindex=True, enable_webdav=True)
    with TestClient(app) as client:
        save_mapping(mapping_path, mapping_doc(mapping_entry("a", "one"), mapping_entry("a/b", "two")))
        assert client.get("/api/v1/meta/map").status_code == 503
        for path in ["/res/", "/res/a", "/res/a/b"]:
            assert client.get(path).status_code == 503
            assert client.request("PROPFIND", path, headers={"Depth": "0"}).status_code == 503
        assert client.put("/api/v1/meta/map", json={"entries": []}).status_code == 200


def test_invalid_put_does_not_create_storage(library_root, data_dir, mapping_path):
    with TestClient(create_app(library_root, data_dir, enable_autoindex=True)) as client:
        body = mapping_doc(mapping_entry("a/b", "one"), mapping_entry("a", "two"))
        assert client.put("/api/v1/meta/map", json=body).status_code == 400
        assert not mapping_path.parent.exists()


def test_ghost_declared_size_is_not_source_size(library_root, data_dir, mapping_path):
    save_mapping(mapping_path, mapping_doc(mapping_entry("ghost", "missing", size_bytes=123456789)))
    with TestClient(create_app(library_root, data_dir, enable_autoindex=True, enable_webdav=True)) as client:
        assert "123456789" not in client.get("/res/").text
        assert "unavailable" in client.get("/res/").text
        result = client.request("PROPFIND", "/res/ghost", headers={"Depth": "0"})
        assert result.status_code == 207
        assert "123456789" not in result.text
        assert "503 Service Unavailable" in result.text
