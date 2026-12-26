# SPDX-FileCopyrightText: 2026 Mehver (https://github.com/Mehver)
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-MITNC-1.0

"""Optional resource representations and compatibility boundaries."""
from xml.etree import ElementTree as ET

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from conftest import mapping_doc, mapping_entry, save_mapping, write_file, write_rfg_zip
from remappable_file_gateway import create_app
from remappable_file_gateway.auth import Scope

DAV = "{DAV:}"


@pytest.fixture
def browsing(library_root, data_dir, mapping_path):
    write_file(library_root, "real.txt", b"hello")
    write_file(library_root, "index-source", b"<script>original</script>")
    save_mapping(mapping_path, mapping_doc(mapping_entry("dir/file.txt", "real.txt"),
                                          mapping_entry("dir/index.html", "index-source"),
                                          mapping_entry("ghost", "missing")))
    with TestClient(create_app(library_root, data_dir, enable_autoindex=True, enable_webdav=True)) as client:
        yield client


def properties(client, path="/res/dir/", body=b"", depth="0"):
    return client.request("PROPFIND", path, headers={} if depth is None else {"Depth": depth}, content=body)


@pytest.mark.parametrize("depth,expected", [("0", 1), ("1", 3)])
def test_dav_depth_and_names(browsing, depth, expected):
    result = properties(browsing, depth=depth)
    assert result.status_code == 207
    assert result.headers["cache-control"] == "no-store"
    assert "local_path" not in result.text and "real.txt" not in result.text
    root = ET.fromstring(result.content)
    assert len(root.findall(DAV + "response")) == expected
    assert root.find(".//" + DAV + "collection") is not None
    if depth == "0":
        assert root.find(".//" + DAV + "getcontentlength") is None


@pytest.mark.parametrize("depth,status", [(None, 403), ("infinity", 403), ("2", 400), ("-1", 400), ("", 400)])
def test_dav_depth_rejection(browsing, depth, status):
    result = properties(browsing, depth=depth)
    assert result.status_code == status
    if status == 403:
        assert ET.fromstring(result.content).find(DAV + "propfind-finite-depth") is not None


def test_dav_property_statuses(browsing):
    body = b'<D:propfind xmlns:D="DAV:" xmlns:X="urn:test"><D:prop><D:displayname/><D:getcontentlength/><X:unknown/><D:getlastmodified/></D:prop></D:propfind>'
    result = properties(browsing, "/res/dir/file.txt", body)
    assert result.status_code == 207
    groups = {p.findtext(DAV + "status"): p.find(DAV + "prop") for p in ET.fromstring(result.content).findall(".//" + DAV + "propstat")}
    assert groups["HTTP/1.1 200 OK"].findtext(DAV + "getcontentlength") == "5"
    assert groups["HTTP/1.1 404 Not Found"].find("{urn:test}unknown") is not None
    assert groups["HTTP/1.1 404 Not Found"].find(DAV + "getlastmodified") is not None
    ghost = properties(browsing, "/res/ghost", body)
    assert ghost.status_code == 207
    assert "HTTP/1.1 503 Service Unavailable" in ghost.text
    assert browsing.get("/res/ghost").status_code == 503
    directory = properties(browsing, body=body)
    assert "HTTP/1.1 404 Not Found" in directory.text


@pytest.mark.parametrize("mode", ["allprop", "propname"])
def test_dav_xml_selectors(browsing, mode):
    body = f'<propfind xmlns="DAV:"><{mode}/></propfind>'.encode()
    result = properties(browsing, "/res/dir/file.txt", body)
    assert result.status_code == 207
    prop = ET.fromstring(result.content).find(".//" + DAV + "prop")
    assert len(prop) == 5
    if mode == "propname":
        assert all(item.text is None and not len(item) for item in prop)


@pytest.mark.parametrize("body", [b"<", b" ", b'<propfind/>',
    b'<propfind xmlns="DAV:"><allprop/><propname/></propfind>',
    b'<propfind xmlns="DAV:"><prop><displayname>value</displayname></prop></propfind>',
    b'<propfind xmlns="DAV:"><allprop><displayname/></allprop></propfind>',
    b'<propfind xmlns="DAV:">text<allprop/></propfind>',
    b'<propfind xmlns="DAV:"><prop bad="x"/></propfind>'])
def test_malformed_selector(browsing, body):
    assert properties(browsing, body=body).status_code == 400


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16", "utf-16-be", "utf-16-le"])
@pytest.mark.parametrize("declaration", [
    '<!DOCTYPE propfind [<!ENTITY secret "expanded">]>',
    '<!DOCTYPE propfind SYSTEM "http://127.0.0.1:9/never">',
    '<!DOCTYPE propfind [<!ENTITY secret SYSTEM "file:///etc/passwd">]>',
])
def test_dtd_entities_forbidden_in_all_encodings(browsing, encoding, declaration):
    body = ('<?xml version="1.0" encoding="' + encoding + '"?>' + declaration +
            '<propfind xmlns="DAV:"><allprop/></propfind>').encode(encoding)
    result = properties(browsing, body=body)
    assert result.status_code == 400
    assert "expanded" not in result.text and "passwd" not in result.text


@pytest.mark.parametrize("body", [b" " * 65537,
    b'<propfind xmlns="DAV:"><prop>' + b"<x/>" * 129 + b'</prop></propfind>',
    b'<propfind xmlns="DAV:"><prop>' + b"<x/>" * 257 + b'</prop></propfind>',
    b'<propfind xmlns="DAV:">' + b'<x>' * 17 + b'</x>' * 17 + b'</propfind>'])
def test_xml_limits(browsing, body):
    assert properties(browsing, body=body).status_code == 413


def test_response_capacity_is_not_truncated(browsing, monkeypatch):
    monkeypatch.setattr("remappable_file_gateway.resource_listing.MAX_RESPONSES", 1)
    result = properties(browsing, depth="1")
    assert result.status_code == 503
    assert ET.fromstring(result.content).find("{urn:rfg}collection-limit") is not None
    assert "multistatus" not in result.text
    page = browsing.get("/res/dir/")
    assert page.status_code == 503 and page.text == "Collection enumeration limit exceeded"
    assert page.headers["cache-control"] == "no-store"
    assert page.headers["content-type"].split(";")[0] == "text/plain"
    head = browsing.head("/res/dir/")
    assert head.status_code == 503 and head.content == b""
    for header in ("cache-control", "content-type", "content-length"):
        assert head.headers[header] == page.headers[header]
    declared = browsing.get("/openapi.json").json()["components"]["responses"]["ResourceUnavailable"]
    assert declared["content"]["text/plain"]["schema"]["type"] == "string"


def test_response_byte_budget_is_not_truncated(browsing, monkeypatch):
    monkeypatch.setattr("remappable_file_gateway.resource_listing.MAX_RESPONSE_BYTES", 128, raising=False)
    result = properties(browsing, depth="1")
    assert result.status_code == 503
    assert "collection-limit" in result.text and "multistatus" not in result.text
    page = browsing.get("/res/dir/")
    assert page.status_code == 503 and page.text == "Collection representation limit exceeded"
    assert page.headers["cache-control"] == "no-store"
    assert page.headers["content-type"].split(";")[0] == "text/plain"


def test_html_not_index_execution_and_head(browsing):
    page = browsing.get("/res/dir/")
    assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in page.text
    assert "../" in page.text and "index.html" in page.text and "5 bytes" in page.text
    assert "<script>" not in page.text
    assert browsing.get("/res/dir/index.html").content == b"<script>original</script>"
    assert browsing.get("/res/dir/file.txt/").status_code == 404
    head = browsing.head("/res/dir/")
    assert head.content == b"" and head.headers["content-length"] == page.headers["content-length"]
    assert "default-src 'none'" in page.headers["content-security-policy"]
    assert browsing.get("/api/v1/meta/map").headers["content-type"].startswith("application/json")
    assert browsing.get("/browse/").status_code == 404
    assert browsing.get("/dav/").status_code == 404


@pytest.mark.parametrize("auto,dav", [(False, True), (True, False), (True, True)])
def test_independent_switches(library_root, data_dir, auto, dav):
    with TestClient(create_app(library_root, data_dir, enable_autoindex=auto, enable_webdav=dav)) as client:
        assert client.get("/res/").status_code == (200 if auto else 404)
        assert properties(client, "/res/").status_code == (207 if dav else 405)
        result = client.options("/res/")
        assert result.status_code == (204 if dav else 405)
        if dav:
            assert set(result.headers["allow"].replace(" ", "").split(",")) == {"GET", "HEAD", "OPTIONS", "PROPFIND"}
            assert "dav" not in result.headers
        for method in ["PUT", "DELETE", "MKCOL", "LOCK", "UNLOCK", "COPY", "MOVE", "PROPPATCH"]:
            rejected = client.request(method, "/res/")
            assert rejected.status_code == 405
            if dav:
                assert set(rejected.headers["allow"].replace(" ", "").split(",")) == {"GET", "HEAD", "OPTIONS", "PROPFIND"}


def test_collection_authorization(library_root, data_dir, mapping_path):
    write_file(library_root, "real", b"hello")
    save_mapping(mapping_path, mapping_doc(mapping_entry("dir/file", "real")))
    class DownloadOnly:
        def authorize(self, request, scope):
            return scope == Scope.RESOURCE_READ
    host = FastAPI()
    host.mount("/prefix", create_app(library_root, data_dir, authorizer=DownloadOnly(), enable_autoindex=True, enable_webdav=True))
    with TestClient(host) as client:
        assert client.get("/prefix/res/dir/file").content == b"hello"
        assert properties(client, "/prefix/res/dir/file").status_code == 207
        for result in [client.get("/prefix/res/dir/"), properties(client, "/prefix/res/dir/", b"<invalid")]:
            assert result.status_code == 403
            assert "file" not in result.text
            assert result.headers["cache-control"] == "no-store"
        assert properties(client, "/prefix/res?virtual_path=dir/file").status_code == 403


def test_bare_root_has_no_query_path_override(browsing):
    result = properties(browsing, "/res?virtual_path=dir/file.txt")
    assert result.status_code == 207
    root = ET.fromstring(result.content)
    assert root.findtext(".//" + DAV + "href") == "/res/"
    assert root.find(".//" + DAV + "collection") is not None


@pytest.mark.parametrize("archive", [False, True])
def test_enhanced_http_matrix(library_root, data_dir, mapping_path, archive):
    if archive:
        write_rfg_zip(library_root, "bundle.rfg.zip", {"data.txt": b"hello"})
        local = "bundle.rfg.zip!/data.txt"
    else:
        write_file(library_root, "real", b"hello")
        local = "real"
    save_mapping(mapping_path, mapping_doc(mapping_entry("v.txt", local)))
    with TestClient(create_app(library_root, data_dir, enhanced_http=True, force_download=True, resource_cache_policy="public")) as client:
        first = client.get("/res/v.txt")
        tag = first.headers["etag"]
        assert first.headers["cache-control"] == "public, max-age=300"
        assert 'filename="v.txt"' in first.headers["content-disposition"]
        for condition in ["*", tag, "W/" + tag, '"other", W/' + tag, '"a,b", ' + tag,
                          ', "other", , W/' + tag + ', ']:
            result = client.get("/res/v.txt", headers={"If-None-Match": condition, "Range": "nonsense"})
            assert result.status_code == 304
            assert result.content == b"" and result.headers["cache-control"] == "public, max-age=300"
        for condition in ['"nope"', "invalid", tag + ", invalid"]:
            assert client.get("/res/v.txt", headers={"If-None-Match": condition}).status_code == 200
        for condition in ["W/" + tag, '"other"', "Wed, 21 Oct 2015 07:28:00 GMT"]:
            result = client.get("/res/v.txt", headers={"Range": "bytes=0-1", "If-Range": condition})
            assert result.status_code == 200 and result.content == b"hello"
        result = client.get("/res/v.txt", headers={"Range": "bytes=0-1", "If-Range": tag})
        assert result.status_code == 206 and result.content == b"he"
        result = client.get("/res/v.txt", headers={"Range": "bytes=0-1", "If-Range": " \t" + tag + " "})
        assert result.status_code == 206 and result.content == b"he"
        assert client.head("/res/v.txt", headers={"Range": "invalid"}).status_code == 200
        bad = client.get("/res/v.txt", headers={"Range": "invalid"})
        assert bad.status_code == 416 and bad.headers["cache-control"] == "no-store"
        assert "content-disposition" not in bad.headers
        assert "last-modified" not in first.headers


@pytest.mark.parametrize("options", [
    {"resource_cache_policy": "private"}, {"resource_cache_policy": "public\r\nX: y"},
    {"resource_cache_max_age": True}, {"resource_cache_max_age": -1},
    {"resource_cache_max_age": 31536001}, {"resource_cache_max_age": "300"},
    {"force_download": 1}, {"enable_autoindex": "false"}])
def test_invalid_options(library_root, data_dir, options):
    with pytest.raises(ValueError):
        create_app(library_root, data_dir, **options)


def test_instance_settings_are_independent(library_root, data_dir, mapping_path):
    write_file(library_root, "real", b"hello")
    save_mapping(mapping_path, mapping_doc(mapping_entry("v.txt", "real")))
    with TestClient(create_app(library_root, data_dir, resource_cache_policy="no-store")) as one, TestClient(create_app(library_root, data_dir)) as two:
        assert one.get("/res/v.txt").headers["cache-control"] == "no-store"
        response = two.get("/res/v.txt")
        assert response.headers["cache-control"] == "no-cache"
        assert two.get("/res/v.txt", headers={"If-None-Match": "*"}).status_code == 200


@pytest.mark.parametrize("mount", ["outer", "outer space", "外部"])
def test_nested_mount_encoding_and_no_scan(library_root, data_dir, mapping_path, monkeypatch, mount):
    from urllib.parse import quote
    name = '目录/a% #?<>".txt'
    write_file(library_root, "private-name", b"original")
    save_mapping(mapping_path, mapping_doc(mapping_entry(name, "private-name")))
    middle, host = FastAPI(), FastAPI()
    middle.mount("/inner", create_app(library_root, data_dir, enable_autoindex=True, enable_webdav=True))
    host.mount("/" + mount, middle)
    prefix = "/" + quote(mount, safe="") + "/inner"
    with TestClient(host) as client:
        monkeypatch.setattr("remappable_file_gateway._api.scan", lambda _: pytest.fail("browse must not scan"))
        page = client.get(prefix + "/res/" + quote("目录", safe="") + "/")
        url = prefix + "/res/" + quote(name, safe="/")
        assert 'href="' + url + '"' in page.text
        assert '&lt;&gt;&quot;' in page.text
        assert client.get(url).content == b"original"
        result = properties(client, prefix + "/res/" + quote("目录", safe="") + "/", depth="1")
        assert url in result.text
        assert "private-name" not in result.text


def test_attachment_header_sanitization(library_root, data_dir, mapping_path):
    from remappable_file_gateway.content import _disposition
    unsafe = _disposition('folder/na\r\n"me-名字.txt')
    assert unsafe.startswith('attachment; filename="na___me-__.txt";')
    assert "\r" not in unsafe and "\n" not in unsafe and "folder" not in unsafe
    assert "%0A" not in unsafe and "%0D" not in unsafe
    write_file(library_root, "real", b"hello")
    save_mapping(mapping_path, mapping_doc(mapping_entry('folder/na"me-名字.txt', "real")))
    from urllib.parse import quote
    with TestClient(create_app(library_root, data_dir, force_download=True)) as client:
        result = client.get("/res/" + quote('folder/na"me-名字.txt', safe="/"))
        value = result.headers["content-disposition"]
        assert value.startswith('attachment; filename="na_me-__.txt";')
        assert "\r" not in value and "\n" not in value and "folder" not in value
        assert "%0A" not in value and "%0D" not in value


def test_body_limit_stops_reading():
    import asyncio
    from fastapi import HTTPException, Request
    from remappable_file_gateway.resource_listing import selector

    calls = []
    async def receive():
        calls.append(1)
        assert len(calls) == 1, "must not consume more body after the limit"
        return {"type": "http.request", "body": b"x" * 65537, "more_body": True}

    request = Request({"type": "http", "method": "PROPFIND", "headers": []}, receive)
    with pytest.raises(HTTPException) as error:
        asyncio.run(selector(request))
    assert error.value.status_code == 413 and len(calls) == 1


@pytest.mark.parametrize("separator", ["\r", "\n"])
def test_dav_displayname_and_href_character_roundtrip(library_root, data_dir, mapping_path, separator):
    name = "before" + separator + "after.txt"
    write_file(library_root, "source", b"original")
    save_mapping(mapping_path, mapping_doc(mapping_entry(name, "source")))
    with TestClient(create_app(library_root, data_dir, enable_webdav=True)) as client:
        result = properties(client, "/res/", depth="1")
        assert result.status_code == 207
        responses = ET.fromstring(result.content).findall(DAV + "response")
        entry = responses[1]
        assert list(entry.findtext(".//" + DAV + "displayname")) == list(name)
        url = entry.findtext(DAV + "href")
        assert ("%0D" if separator == "\r" else "%0A") in url
        assert client.get(url).content == b"original"
        direct = properties(client, url)
        assert direct.status_code == 207
        assert ET.fromstring(direct.content).findtext(".//" + DAV + "displayname") == name


def test_xml_serialization_preserves_carriage_return():
    from remappable_file_gateway.resource_listing import xml_response
    element = ET.Element(DAV + "displayname")
    element.text = "a\rb\nc"
    result = xml_response(element, 200)
    assert b"&#13;" in result.body
    assert ET.fromstring(result.body).text == element.text


def test_dav_budget_counts_serialized_carriage_return_references(library_root, data_dir, mapping_path, monkeypatch):
    from urllib.parse import quote
    name = "before" + "\r" * 100 + "after"
    write_file(library_root, "source", b"original")
    save_mapping(mapping_path, mapping_doc(mapping_entry(name, "source")))
    with TestClient(create_app(library_root, data_dir, enable_webdav=True)) as client:
        url = "/res/" + quote(name, safe="")
        result = properties(client, url)
        assert result.status_code == 207
        serialized = result.content
        unescaped = serialized.replace(b"&#13;", b"\r")
        budget = (len(serialized) + len(unescaped)) // 2
        assert len(unescaped) < budget < len(serialized)
        monkeypatch.setattr("remappable_file_gateway.resource_listing.MAX_RESPONSE_BYTES", budget)
        limited = properties(client, url)
        assert limited.status_code == 503
        assert b"multistatus" not in limited.content and b"collection-limit" in limited.content


def test_resource_read_protects_every_representation(library_root, data_dir):
    class Denied:
        def authorize(self, request, scope):
            return False
    with TestClient(create_app(library_root, data_dir, authorizer=Denied(), enable_autoindex=True, enable_webdav=True)) as client:
        for method in ["GET", "HEAD", "PROPFIND", "OPTIONS"]:
            result = client.request(method, "/res/")
            assert result.status_code == 403
            assert result.headers["cache-control"] == "no-store"


def test_opt_in_mounted_listing_and_dav(library_root, data_dir, mapping_path):
    write_file(library_root, "source.txt", b"hello")
    save_mapping(mapping_path, mapping_doc(mapping_entry("docs/a & b.txt", "source.txt")))
    host = FastAPI()
    host.mount("/rfg", create_app(library_root, data_dir, enable_autoindex=True, enable_webdav=True))
    with TestClient(host) as client:
        page = client.get("/rfg/res/docs/")
        assert page.status_code == 200
        assert 'href="/rfg/res/docs/a%20%26%20b.txt"' in page.text
        assert "a &amp; b.txt" in page.text
        assert "source.txt" not in page.text
        assert page.headers["cache-control"] == "no-store"
        result = client.request("PROPFIND", "/rfg/res/", headers={"Depth": "1"})
        assert result.status_code == 207
        assert len(ET.fromstring(result.content).findall("{DAV:}response")) == 2
        assert client.get("/rfg/res/docs/a%20%26%20b.txt").content == b"hello"


def test_factory_tree_validation_and_failed_put(library_root, data_dir, mapping_path):
    conflict = mapping_doc(mapping_entry("a", "one"), mapping_entry("a/b", "two"))
    save_mapping(mapping_path, conflict)
    with pytest.raises(ValueError, match=r"entries\[.*a/b"):
        create_app(library_root, data_dir, enable_autoindex=True)
    save_mapping(mapping_path, {"entries": []})
    with TestClient(create_app(library_root, data_dir, enable_webdav=True)) as client:
        before = mapping_path.read_bytes()
        assert client.put("/api/v1/meta/map", json=conflict).status_code == 400
        assert mapping_path.read_bytes() == before
        save_mapping(mapping_path, conflict)
        assert client.request("PROPFIND", "/res/", headers={"Depth": "0"}).status_code == 503
        assert client.put("/api/v1/meta/map", json={"entries": []}, headers={"If-Match": '"old"'}).status_code == 200


def test_default_compatibility(library_root, data_dir, mapping_path):
    write_file(library_root, "a.txt", b"hello")
    save_mapping(mapping_path, mapping_doc(mapping_entry("a.txt", "a.txt")))
    with TestClient(create_app(library_root, data_dir)) as client:
        assert client.get("/res/").status_code == 404
        assert client.request("PROPFIND", "/res/a.txt").status_code == 405
        assert client.options("/res/a.txt").status_code == 405
        response = client.get("/res/a.txt")
        assert response.headers["cache-control"] == "no-cache"
        assert "content-disposition" not in response.headers
        assert client.get("/res/a.txt", headers={"If-None-Match": "W/" + response.headers["etag"]}).status_code == 200
        assert client.head("/res/a.txt", headers={"Range": "bytes=0-1"}).status_code == 206


def test_delivery_options(library_root, data_dir, mapping_path):
    write_file(library_root, "a.txt", b"hello")
    save_mapping(mapping_path, mapping_doc(mapping_entry("folder/名字.txt", "a.txt")))
    app = create_app(library_root, data_dir, enhanced_http=True, force_download=True,
                     resource_cache_policy="public", resource_cache_max_age=60)
    with TestClient(app) as client:
        first = client.get("/res/folder/名字.txt")
        assert first.headers["cache-control"] == "public, max-age=60"
        assert "filename*=UTF-8''" in first.headers["content-disposition"]
        tag = first.headers["etag"]
        assert client.get("/res/folder/名字.txt", headers={"If-None-Match": '"other", W/' + tag}).status_code == 304
        assert client.get("/res/folder/名字.txt", headers={"Range": "bytes=0-1", "If-Range": '"other"'}).status_code == 200
        assert client.head("/res/folder/名字.txt", headers={"Range": "bytes=0-1"}).status_code == 200
