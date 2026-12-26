# SPDX-FileCopyrightText: 2026 Mehver (https://github.com/Mehver)
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-MITNC-1.0

"""Real loopback HTTP and WebDAV smoke tests through Uvicorn and httpx."""
from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from html.parser import HTMLParser
from urllib.parse import quote
from xml.etree import ElementTree as ET

import httpx
import uvicorn
from fastapi import FastAPI

from conftest import mapping_doc, mapping_entry, save_mapping, write_file, write_rfg_zip
from remappable_file_gateway import ArchiveLimits
from remappable_file_gateway import create_app
from remappable_file_gateway.auth import Scope

DAV = "{DAV:}"
PROPFIND_PROPERTIES = (
    b'<D:propfind xmlns:D="DAV:" xmlns:X="urn:test"><D:prop>'
    b"<D:getcontentlength/><D:getetag/><D:resourcetype/><X:unknown/>"
    b"</D:prop></D:propfind>"
)
HELLO_BYTES = b"hello over real tcp"
INDEX_BYTES = b"<html><script>do-not-run()</script></html>"
ROOT_BYTES = b"root content for range"
SPECIAL_BYTES = b"special payload"
ESCAPE_BYTES = b"escaped payload"
ZIP_BYTES = b"zip member content"


@contextmanager
def uvicorn_server(
    app: FastAPI,
    *,
    startup_timeout: float = 10.0,
    shutdown_timeout: float = 10.0,
) -> Iterator[str]:
    """Serve *app* on an ephemeral 127.0.0.1 port and clean up the thread."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = int(sock.getsockname()[1])
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        loop="asyncio",
        http="h11",
        lifespan="on",
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)
    errors: list[BaseException] = []

    def run() -> None:
        try:
            server.run(sockets=[sock])
        except BaseException as error:
            errors.append(error)

    thread = threading.Thread(target=run, name="rfg-http-smoke", daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + startup_timeout
        while not server.started:
            if errors:
                raise RuntimeError("Uvicorn failed to start") from errors[0]
            if not thread.is_alive():
                raise RuntimeError("Uvicorn exited before startup")
            if time.monotonic() >= deadline:
                raise RuntimeError("Uvicorn startup timed out")
            time.sleep(0.01)
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=shutdown_timeout)
        if thread.is_alive():
            server.force_exit = True
            thread.join(timeout=shutdown_timeout)
        try:
            sock.close()
        except OSError:
            pass
        if thread.is_alive():
            raise RuntimeError("Uvicorn did not shut down")


@contextmanager
def live_client(app: FastAPI) -> Iterator[httpx.Client]:
    with uvicorn_server(app) as base_url:
        with httpx.Client(base_url=base_url, trust_env=False, timeout=5.0) as client:
            yield client


def mount_host(rfg_app: FastAPI) -> FastAPI:
    host = FastAPI()
    host.mount("/rfg", rfg_app)
    return host


def res_url(virtual_path: str = "", *, collection: bool = False) -> str:
    url = "/rfg/res/" + quote(virtual_path, safe="/")
    if virtual_path and collection:
        url += "/"
    return url


def populate_library(library_root, mapping_path) -> None:
    write_file(library_root, "storage/hello.bin", HELLO_BYTES)
    write_file(library_root, "storage/index-source.html", INDEX_BYTES)
    write_file(library_root, "storage/root-source.bin", ROOT_BYTES)
    write_file(library_root, "storage/special-source.bin", SPECIAL_BYTES)
    write_file(library_root, "storage/escape-source.bin", ESCAPE_BYTES)
    write_rfg_zip(library_root, "pack.rfg.zip", {"doc.txt": ZIP_BYTES})
    save_mapping(
        mapping_path,
        mapping_doc(
            mapping_entry("dir/hello.txt", "storage/hello.bin"),
            mapping_entry("dir/index.html", "storage/index-source.html"),
            mapping_entry("root.txt", "storage/root-source.bin"),
            mapping_entry("archive/doc.txt", "pack.rfg.zip!/doc.txt"),
            mapping_entry("特殊 目录/你好 #1.txt", "storage/special-source.bin"),
            mapping_entry("escape/<b>&.txt", "storage/escape-source.bin"),
        ),
    )


def full_host(library_root, data_dir, mapping_path, **overrides):
    populate_library(library_root, mapping_path)
    options = dict(
        enable_autoindex=True,
        enable_webdav=True,
        enhanced_http=True,
        resource_cache_policy="public",
        resource_cache_max_age=60,
        force_download=True,
        archive_limits=ArchiveLimits(),
    )
    options.update(overrides)
    return mount_host(create_app(library_root, data_dir, **options))


class _AnchorParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag, attrs) -> None:
        if tag == "a":
            href = dict(attrs).get("href")
            if href is not None:
                self._href = href
                self._text = []

    def handle_data(self, data) -> None:
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag) -> None:
        if tag == "a" and self._href is not None:
            self.links.append((self._href, "".join(self._text)))
            self._href = None
            self._text = []


def page_links(page: str) -> list[tuple[str, str]]:
    parser = _AnchorParser()
    parser.feed(page)
    return parser.links


def test_default_switches_disable_optional_http_and_dav(
    library_root, data_dir, mapping_path
):
    populate_library(library_root, mapping_path)
    app = mount_host(create_app(library_root, data_dir))
    with live_client(app) as client:
        for method in ("GET", "HEAD"):
            response = client.request(method, "/rfg/res/")
            assert response.status_code == 404
        for method in ("OPTIONS", "PROPFIND"):
            response = client.request(method, "/rfg/res/")
            assert response.status_code == 405
        health = client.get("/rfg/api/v1/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok", "product": "RemappableFileGateway"}


def test_autoindex_browsing_over_real_http(library_root, data_dir, mapping_path):
    app = full_host(library_root, data_dir, mapping_path)
    with live_client(app) as client:
        root = client.get(res_url())
        assert root.status_code == 200
        assert root.headers["content-type"].startswith("text/html")
        assert root.headers["cache-control"] == "no-store"
        root_links = dict(page_links(root.text))
        expected_root = {
            res_url("archive", collection=True),
            res_url("dir", collection=True),
            res_url("escape", collection=True),
            res_url("特殊 目录", collection=True),
            res_url("root.txt"),
        }
        assert set(root_links) == expected_root
        for href, label in page_links(root.text):
            assert href.startswith("/rfg/")
            assert href.isascii() and " " not in href
            assert label
        assert "%E7%89%B9%E6%AE%8A%20%E7%9B%AE%E5%BD%95/" in root.text

        dir_page = client.get(res_url("dir", collection=True))
        assert dir_page.status_code == 200
        assert dir_page.headers["content-type"].startswith("text/html")
        dir_links = page_links(dir_page.text)
        assert (res_url(), "../") in dir_links
        assert dict(dir_links)[res_url("dir/hello.txt")] == "hello.txt"
        assert dict(dir_links)[res_url("dir/index.html")] == "index.html"
        head = client.head(res_url("dir", collection=True))
        assert head.status_code == 200
        assert head.content == b""
        assert head.headers["content-length"] == dir_page.headers["content-length"]

        escape_page = client.get(res_url("escape", collection=True))
        assert escape_page.status_code == 200
        escape_href = res_url("escape/<b>&.txt")
        assert escape_href == "/rfg/res/escape/%3Cb%3E%26.txt"
        assert dict(page_links(escape_page.text))[escape_href] == "<b>&.txt"
        assert "&lt;b&gt;&amp;.txt" in escape_page.text
        assert "<b>&.txt" not in escape_page.text

        special_collection = res_url("特殊 目录", collection=True)
        special_page = client.get(special_collection)
        assert special_page.status_code == 200
        special_href = res_url("特殊 目录/你好 #1.txt")
        assert "%E4%BD%A0%E5%A5%BD%20%231.txt" in special_href
        assert dict(page_links(special_page.text))[special_href] == "你好 #1.txt"
        for href, _label in page_links(special_page.text):
            assert href.startswith("/rfg/")

        for page in (root, dir_page, escape_page, special_page):
            assert str(library_root) not in page.text
            assert "storage/" not in page.text
            assert "pack.rfg.zip" not in page.text

        hello = client.get(res_url("dir/hello.txt"))
        assert hello.status_code == 200
        assert hello.content == HELLO_BYTES
        index = client.get(res_url("dir/index.html"))
        assert index.status_code == 200
        assert index.content == INDEX_BYTES


def test_http_delivery_over_real_tcp(library_root, data_dir, mapping_path):
    app = full_host(library_root, data_dir, mapping_path)
    with live_client(app) as client:
        path = res_url("root.txt")
        first = client.get(path)
        assert first.status_code == 200
        assert first.content == ROOT_BYTES
        assert first.headers["accept-ranges"] == "bytes"
        assert first.headers["cache-control"] == "public, max-age=60"
        assert "last-modified" not in first.headers
        etag = first.headers["etag"]
        assert etag.startswith('"') and etag.endswith('"')

        partial = client.get(path, headers={"Range": "bytes=0-3"})
        assert partial.status_code == 206
        assert partial.content == ROOT_BYTES[:4]
        assert partial.headers["content-range"] == f"bytes 0-3/{len(ROOT_BYTES)}"
        assert partial.headers["cache-control"] == "public, max-age=60"

        for condition in ("*", etag):
            cached = client.get(path, headers={"If-None-Match": condition})
            assert cached.status_code == 304
            assert cached.content == b""
            assert cached.headers["cache-control"] == "public, max-age=60"

        matched = client.get(path, headers={"Range": "bytes=0-3", "If-Range": etag})
        assert matched.status_code == 206
        assert matched.content == ROOT_BYTES[:4]
        unmatched = client.get(path, headers={"Range": "bytes=0-3", "If-Range": '"other"'})
        assert unmatched.status_code == 200
        assert unmatched.content == ROOT_BYTES

        head = client.head(path, headers={"Range": "bytes=0-3"})
        assert head.status_code == 200
        assert head.content == b""
        assert head.headers["content-length"] == str(len(ROOT_BYTES))

        special_path = res_url("特殊 目录/你好 #1.txt")
        attachment = client.get(special_path)
        assert attachment.status_code == 200
        assert attachment.content == SPECIAL_BYTES
        disposition = attachment.headers["content-disposition"]
        assert disposition.startswith("attachment;")
        fallback = disposition.split('filename="', 1)[1].split('"', 1)[0]
        assert fallback.isascii()
        assert "filename*=UTF-8''" + quote("你好 #1.txt", safe="") in disposition
        assert "\r" not in disposition and "\n" not in disposition
        assert attachment.headers["cache-control"] == "public, max-age=60"

        zip_path = res_url("archive/doc.txt")
        zip_full = client.get(zip_path)
        assert zip_full.status_code == 200
        assert zip_full.content == ZIP_BYTES
        assert zip_full.headers["cache-control"] == "public, max-age=60"
        zip_part = client.get(zip_path, headers={"Range": "bytes=0-2"})
        assert zip_part.status_code == 206
        assert zip_part.content == ZIP_BYTES[:3]
        assert zip_part.headers["content-range"] == f"bytes 0-2/{len(ZIP_BYTES)}"


def test_webdav_discovery_over_real_http(library_root, data_dir, mapping_path):
    app = full_host(library_root, data_dir, mapping_path)
    with live_client(app) as client:
        dir_path = res_url("dir", collection=True)
        for target in (res_url(), dir_path):
            options = client.options(target)
            assert options.status_code == 204
            assert options.headers["allow"] == "GET, HEAD, OPTIONS, PROPFIND"
            assert "dav" not in {name.lower() for name in options.headers}

        depth_one = client.request("PROPFIND", dir_path, headers={"Depth": "1"})
        assert depth_one.status_code == 207
        assert depth_one.headers["cache-control"] == "no-store"
        multistatus = ET.fromstring(depth_one.content)
        assert multistatus.tag == DAV + "multistatus"
        responses = multistatus.findall(DAV + "response")
        assert len(responses) == 3
        hrefs = [response.findtext(DAV + "href") for response in responses]
        assert hrefs == [dir_path, res_url("dir/hello.txt"), res_url("dir/index.html")]
        for href in hrefs:
            assert href is not None and href.startswith("/rfg/res/")
        assert responses[0].find(".//" + DAV + "collection") is not None
        for file_response in responses[1:]:
            assert file_response.find(".//" + DAV + "collection") is None
        assert str(library_root) not in depth_one.text
        assert "storage/" not in depth_one.text

        file_path = res_url("root.txt")
        file_get = client.get(file_path)
        assert file_get.status_code == 200
        file_etag = file_get.headers["etag"]
        depth_zero = client.request(
            "PROPFIND", file_path, headers={"Depth": "0"}, content=PROPFIND_PROPERTIES
        )
        assert depth_zero.status_code == 207
        file_multistatus = ET.fromstring(depth_zero.content)
        file_responses = file_multistatus.findall(DAV + "response")
        assert len(file_responses) == 1
        assert file_responses[0].findtext(DAV + "href") == file_path
        propstats = {}
        for propstat in file_responses[0].findall(DAV + "propstat"):
            propstats[propstat.findtext(DAV + "status")] = propstat.find(DAV + "prop")
        ok_props = propstats["HTTP/1.1 200 OK"]
        assert ok_props.findtext(DAV + "getcontentlength") == str(len(ROOT_BYTES))
        assert ok_props.findtext(DAV + "getetag") == file_etag
        assert ok_props.find(DAV + "resourcetype") is not None
        missing_props = propstats["HTTP/1.1 404 Not Found"]
        assert missing_props.find("{urn:test}unknown") is not None

        for headers in ({}, {"Depth": "infinity"}):
            rejected = client.request("PROPFIND", dir_path, headers=headers)
            assert rejected.status_code == 403
            error_xml = ET.fromstring(rejected.content)
            assert error_xml.tag == DAV + "error"
            assert error_xml.find(DAV + "propfind-finite-depth") is not None

        expected_allow = {"GET", "HEAD", "OPTIONS", "PROPFIND"}
        for method in (
            "PUT",
            "DELETE",
            "MKCOL",
            "LOCK",
            "UNLOCK",
            "COPY",
            "MOVE",
            "PROPPATCH",
        ):
            rejected = client.request(method, dir_path)
            assert rejected.status_code == 405
            allow = {part.strip() for part in rejected.headers["allow"].split(",")}
            assert allow == expected_allow
        assert client.get(file_path).content == ROOT_BYTES


def test_resource_read_without_list_scope_over_real_http(
    library_root, data_dir, mapping_path
):
    write_file(library_root, "storage/file.bin", b"secret bytes")
    save_mapping(
        mapping_path,
        mapping_doc(mapping_entry("dir/file", "storage/file.bin")),
    )

    class ReadOnly:
        def authorize(self, _request, scope):
            return scope == Scope.RESOURCE_READ

    app = mount_host(
        create_app(
            library_root,
            data_dir,
            authorizer=ReadOnly(),
            enable_autoindex=True,
            enable_webdav=True,
        )
    )
    with live_client(app) as client:
        file_response = client.get("/rfg/res/dir/file")
        assert file_response.status_code == 200
        assert file_response.content == b"secret bytes"
        file_propfind = client.request(
            "PROPFIND", "/rfg/res/dir/file", headers={"Depth": "0"}
        )
        assert file_propfind.status_code == 207

        directory_html = client.get("/rfg/res/dir/")
        assert directory_html.status_code == 403
        assert directory_html.headers["cache-control"] == "no-store"
        directory_propfind = client.request(
            "PROPFIND", "/rfg/res/dir/", headers={"Depth": "1"}
        )
        assert directory_propfind.status_code == 403
        assert directory_propfind.headers["cache-control"] == "no-store"
        assert "file" not in directory_html.text
        assert "file" not in directory_propfind.text


def test_archive_policy_denial_over_real_http(library_root, data_dir, mapping_path):
    write_rfg_zip(
        library_root,
        "pack.rfg.zip",
        {"doc.txt": b"too large", "ok.txt": b"x"},
    )
    save_mapping(
        mapping_path,
        mapping_doc(
            mapping_entry("denied", "pack.rfg.zip!/doc.txt"),
            mapping_entry("allowed", "pack.rfg.zip!/ok.txt"),
        ),
    )
    app = mount_host(
        create_app(
            library_root,
            data_dir,
            enable_autoindex=True,
            enable_webdav=True,
            archive_limits=ArchiveLimits(max_member_bytes=1),
        )
    )
    with live_client(app) as client:
        denied = client.get("/rfg/res/denied")
        assert denied.status_code == 403
        assert denied.headers["cache-control"] == "no-store"
        assert denied.json() == {"error": {"code": "archive_policy_denied"}}
        head = client.head("/rfg/res/denied")
        assert head.status_code == 403
        assert head.content == b""
        assert head.headers["cache-control"] == "no-store"

        allowed = client.get("/rfg/res/allowed")
        assert allowed.status_code == 200
        assert allowed.content == b"x"
        assert client.get("/rfg/res/unmapped").status_code == 404
        listing = client.get("/rfg/res/")
        assert listing.status_code == 200
        assert "forbidden" in listing.text
        dav = client.request("PROPFIND", "/rfg/res/", headers={"Depth": "1"})
        assert dav.status_code == 207
