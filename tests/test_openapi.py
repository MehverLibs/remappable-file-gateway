# SPDX-FileCopyrightText: 2026 Mehver (https://github.com/Mehver)
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-MITNC-1.0

"""Validate the canonical 3.2 contract, not generated FastAPI routes."""
from pathlib import Path
import re
from urllib.parse import unquote

import pytest
import yaml
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from openapi_spec_validator import OpenAPIV32SpecValidator

from remappable_file_gateway import __version__
from remappable_file_gateway import create_app
from remappable_file_gateway.mapping import safe_path
from remappable_file_gateway.resource_tree import Node, href
from starlette.requests import Request


def canonical_schema():
    return yaml.safe_load((Path(__file__).resolve().parents[1] / "docs/api/openapi.yaml").read_text())


PATH_VECTORS = [
    "a", "dir/file", "dir", "dir/", "dir//", "../", "a/../b", "a/./b",
    "", "/", "/a", "a//b", "a\\b", "a\x00b", "a\n\\b", "a\n\x00b",
    "a\n/../b", "a\n/./b", "a\n/b", "a\nb", "a\rb", "a\tb", "a\n",
    ".", "..", "a/.", "a/..", "a/.\n", "a/..\n", "目录/文件",
]


@pytest.mark.parametrize("path", PATH_VECTORS)
def test_mapping_path_schema_matches_runtime(path):
    schema = canonical_schema()["components"]["schemas"]["SafePath"]
    try:
        safe_path(path)
        expected = True
    except ValueError:
        expected = False
    assert Draft202012Validator(schema).is_valid(path) == expected


@pytest.mark.parametrize("path,valid", [
    ("file", True), ("dir", True), ("dir/", True), ("dir//", False),
    ("../", False), ("a\n/b/", True), ("a\n/../b/", False), ("", False), ("/", False),
])
def test_resource_url_parameter_schema(path, valid):
    schema = canonical_schema()
    reference = schema["components"]["parameters"]["VirtualPath"]["schema"]["$ref"]
    assert reference != "#/components/schemas/SafePath"
    assert Draft202012Validator(schema["components"]["schemas"][reference.rsplit("/", 1)[-1]]).is_valid(path) == valid


def test_generated_hrefs_match_resource_parameter_schema():
    schema = canonical_schema()
    reference = schema["components"]["parameters"]["VirtualPath"]["schema"]["$ref"]
    validator = Draft202012Validator(schema["components"]["schemas"][reference.rsplit("/", 1)[-1]])
    request = Request({"type": "http", "root_path": "/host", "headers": []})
    for node in [Node("file", {"virtual_path": "file"}), Node("dir"), Node("dir/child"), Node("line\nname")]:
        url = href(request, node)
        assert validator.is_valid(unquote(url.removeprefix("/host/res/")))
    assert href(request, Node("")) == "/host/res/"
    assert "/res" in schema["paths"] and "/res/" in schema["paths"]


def test_canonical_contract(library_root, data_dir):
    canonical = yaml.safe_load((Path(__file__).resolve().parents[1] / "docs/api/openapi.yaml").read_text())
    OpenAPIV32SpecValidator(canonical).validate()
    assert canonical["openapi"] == "3.2.0"
    assert canonical["info"]["version"] == __version__ == "2.0.0"
    assert "207" in canonical["paths"]["/res/{virtual_path}"]["additionalOperations"]["PROPFIND"]["responses"]
    with TestClient(create_app(library_root, data_dir)) as client:
        assert client.get("/openapi.json").json() == canonical
        assert client.get("/docs").status_code == 200


def test_release_metadata_matches_package_version():
    root = Path(__file__).resolve().parents[1]
    pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'(?m)^version\s*=\s*"([^"]+)"\s*$', pyproject)
    assert match is not None
    version = match.group(1)
    assert __version__ == version
    assert canonical_schema()["info"]["version"] == version
    pin = f"remappable-file-gateway=={version}"
    assert (root / "example/requirements.txt").read_text(encoding="utf-8").splitlines()[0] == pin
    for filename in ("README.md", "example/README.md"):
        assert pin in (root / filename).read_text(encoding="utf-8")
