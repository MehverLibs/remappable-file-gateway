# SPDX-FileCopyrightText: 2026 Mehver (https://github.com/Mehver)
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-MITNC-1.0

"""Bounded HTML and read-only DAV representations of a resource view."""
from __future__ import annotations

import html
import mimetypes
from xml.etree import ElementTree as ET

from defusedxml.ElementTree import DefusedXMLParser
from defusedxml.common import DefusedXmlException
from fastapi import HTTPException, Request
from fastapi.responses import PlainTextResponse, Response
from starlette.concurrency import run_in_threadpool

from .content import _etag
from .resource_tree import Node, ResourceView, href

MAX_BODY = 65536
MAX_PROPERTIES = 128
MAX_ELEMENTS = 256
MAX_DEPTH = 16
MAX_RESPONSES = 10000
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
DAV = "{DAV:}"
ET.register_namespace("D", "DAV:")
ET.register_namespace("rfg", "urn:rfg")
PROPERTIES = tuple(DAV + name for name in (
    "displayname", "resourcetype", "getcontentlength", "getcontenttype", "getetag"))
NO_STORE = {"Cache-Control": "no-store"}


def _xml_bytes(element: ET.Element, *, declaration: bool = False) -> bytes:
    # Literal CR in XML text is normalized to LF on parse; a reference is not.
    return ET.tostring(element, encoding="utf-8", xml_declaration=declaration).replace(b"\r", b"&#13;")


def xml_response(element: ET.Element, status: int) -> Response:
    return Response(_xml_bytes(element, declaration=True),
                    status_code=status, media_type="application/xml", headers=NO_STORE)


def dav_error(status: int, name: str, *, namespace: str = "DAV:") -> Response:
    element = ET.Element(DAV + "error")
    ET.SubElement(element, "{" + namespace + "}" + name)
    return xml_response(element, status)


def listing(request: Request, view: ResourceView, node: Node) -> Response:
    children = view.children.get(node.path, [])
    if len(children) > MAX_RESPONSES:
        return listing_limit(request, "Collection enumeration limit exceeded")
    rows = []
    budget = 0
    if node.path:
        parent = node.path.rsplit("/", 1)[0] if "/" in node.path else ""
        rows.append(f'<li><a href="{html.escape(href(request, view.nodes[parent]), quote=True)}">../</a></li>')
        budget += len(rows[-1].encode("utf-8"))
    for child in children:
        size = ("" if child.collection else str(child.source.size) + " bytes" if child.source
                else "forbidden" if view.policy_denied(child) else "unavailable")
        label = html.escape(child.name) + ("/" if child.collection else "")
        rows.append(f'<li><a href="{html.escape(href(request, child), quote=True)}">{label}</a> {size}</li>')
        budget += len(rows[-1].encode("utf-8"))
        if budget > MAX_RESPONSE_BYTES:
            return listing_limit(request, "Collection representation limit exceeded")
    title = "Index of /" + html.escape(node.path)
    body = f'<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{title}</title></head><body><h1>{title}</h1><ul>{"".join(rows)}</ul></body></html>'
    encoded = body.encode("utf-8")
    if len(encoded) > MAX_RESPONSE_BYTES:
        return listing_limit(request, "Collection representation limit exceeded")
    headers = {**NO_STORE, "X-Content-Type-Options": "nosniff",
               "Content-Security-Policy": "default-src 'none'; base-uri 'none'; frame-ancestors 'none'"}
    return Response(encoded if request.method != "HEAD" else b"", media_type="text/html", headers={
        **headers, "Content-Length": str(len(encoded))})


def listing_limit(request: Request, message: str) -> Response:
    response = PlainTextResponse(message, status_code=503, headers=NO_STORE)
    if request.method == "HEAD":
        response.body = b""
    return response


class BoundedTreeBuilder(ET.TreeBuilder):
    def __init__(self):
        super().__init__()
        self.depth = self.count = 0

    def start(self, tag, attrs):
        self.depth += 1
        self.count += 1
        if self.depth > MAX_DEPTH or self.count > MAX_ELEMENTS:
            raise HTTPException(413, "XML structure limit exceeded", headers=NO_STORE)
        return super().start(tag, attrs)

    def end(self, tag):
        result = super().end(tag)
        self.depth -= 1
        return result


async def selector(request: Request) -> tuple[str, list[str]]:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY:
            raise HTTPException(413, "XML body limit exceeded", headers=NO_STORE)
        body.extend(chunk)
    if not body:
        return "allprop", []
    try:
        parser = DefusedXMLParser(target=BoundedTreeBuilder(), forbid_dtd=True,
                                  forbid_entities=True, forbid_external=True)
        parser.feed(bytes(body))
        root = parser.close()
    except (ET.ParseError, DefusedXmlException, ValueError) as error:
        raise HTTPException(400, "invalid PROPFIND XML", headers=NO_STORE) from error
    if root.tag != DAV + "propfind" or root.attrib or len(root) != 1:
        raise HTTPException(400, "invalid PROPFIND selector", headers=NO_STORE)
    chosen = root[0]
    if (chosen.tag not in {DAV + "allprop", DAV + "propname", DAV + "prop"} or chosen.attrib
            or (root.text or "").strip() or (chosen.tail or "").strip() or (chosen.text or "").strip()):
        raise HTTPException(400, "invalid PROPFIND selector", headers=NO_STORE)
    mode = chosen.tag[len(DAV):]
    if mode != "prop" and len(chosen):
        raise HTTPException(400, "invalid PROPFIND selector", headers=NO_STORE)
    if len(chosen) > MAX_PROPERTIES:
        raise HTTPException(413, "property limit exceeded", headers=NO_STORE)
    names = []
    for prop in chosen:
        if len(prop) or prop.attrib or (prop.text or "").strip() or (prop.tail or "").strip():
            raise HTTPException(400, "invalid property selector", headers=NO_STORE)
        if prop.tag not in names:
            names.append(prop.tag)
    return mode, names


def property_value(node: Node, name: str, *, policy_denied: bool = False) -> tuple[int, str | None]:
    if name == DAV + "displayname":
        return 200, node.name
    if name == DAV + "resourcetype":
        return 200, None
    if name not in PROPERTIES or node.collection:
        return 404, None
    if name == DAV + "getcontenttype":
        return 200, mimetypes.guess_type(node.path)[0] or "application/octet-stream"
    if node.source is None:
        return (403 if policy_denied else 503), None
    if name == DAV + "getcontentlength":
        return 200, str(node.source.size)
    return 200, _etag(node.entry, node.source)


async def propfind(request: Request, view: ResourceView, node: Node) -> Response:
    depth = request.headers.get("depth", "infinity")
    if depth == "infinity":
        return dav_error(403, "propfind-finite-depth")
    if depth not in {"0", "1"}:
        return dav_error(400, "invalid-depth", namespace="urn:rfg")
    children = view.children.get(node.path, []) if node.collection and depth == "1" else []
    if len(children) + 1 > MAX_RESPONSES:
        return dav_error(503, "collection-limit", namespace="urn:rfg")
    mode, requested = await selector(request)
    return await run_in_threadpool(_render_properties, request, view, node, children, mode, requested)


def _render_properties(request: Request, view: ResourceView, node: Node,
                       children: list[Node], mode: str, requested: list[str]) -> Response:
    result = ET.Element(DAV + "multistatus")
    budget = 128  # Declaration and multistatus wrapper allowance.
    for current in [node, *children]:
        response = ET.SubElement(result, DAV + "response")
        ET.SubElement(response, DAV + "href").text = href(request, current)
        names = requested if mode == "prop" else list(PROPERTIES[:2] if current.collection else PROPERTIES)
        groups: dict[int, ET.Element] = {}
        denied = view.policy_denied(current)
        for name in names:
            status, value = property_value(current, name, policy_denied=denied)
            if mode == "propname":
                status, value = 200, None
            if status not in groups:
                propstat = ET.SubElement(response, DAV + "propstat")
                groups[status] = ET.SubElement(propstat, DAV + "prop")
                phrase = {200: "OK", 403: "Forbidden", 404: "Not Found", 503: "Service Unavailable"}[status]
                ET.SubElement(propstat, DAV + "status").text = f"HTTP/1.1 {status} {phrase}"
                if status == 403:
                    error = ET.SubElement(propstat, DAV + "error")
                    ET.SubElement(error, "{urn:rfg}archive-policy-denied")
            element = ET.SubElement(groups[status], name)
            element.text = value
            if name == DAV + "resourcetype" and current.collection and mode != "propname":
                ET.SubElement(element, DAV + "collection")
        if not names:
            propstat = ET.SubElement(response, DAV + "propstat")
            ET.SubElement(propstat, DAV + "prop")
            ET.SubElement(propstat, DAV + "status").text = "HTTP/1.1 200 OK"
        budget += len(_xml_bytes(response))
        if budget > MAX_RESPONSE_BYTES:
            return dav_error(503, "collection-limit", namespace="urn:rfg")
    response = xml_response(result, 207)
    if len(response.body) > MAX_RESPONSE_BYTES:
        return dav_error(503, "collection-limit", namespace="urn:rfg")
    return response
