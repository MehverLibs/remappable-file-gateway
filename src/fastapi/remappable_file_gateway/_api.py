# SPDX-FileCopyrightText: 2026 Mehver (https://github.com/Mehver)
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-MITNC-1.0

"""Stable RFG API contract.
 
Public routes are /api/v1/health, /api/v1/meta/local, /api/v1/meta/map,
/api/v1/hashes, and GET/HEAD /res/{virtual_path}. Optional HTML collections and
read-only DAV discovery share /res. The public create_app factory keeps these
integrations and enhanced HTTP semantics disabled by default.
 
.. rubric:: Optimistic concurrency for mapping
 
``GET /api/v1/meta/map`` returns an ``ETag`` derived from the canonical mapping
bytes.  ``PUT /api/v1/meta/map`` may include an ``If-Match`` header; when
present and the value does not match the current ETag the server responds
``412 Precondition Failed``.  Omitted ``If-Match`` preserves single-user
last-write-wins semantics.  Read / compare / write is serialised in-process.
 
.. rubric:: Mapping recovery
 
If the on-disk mapping file is corrupt (cannot be parsed), a valid ``PUT``
atomically replaces it regardless of an optional ``If-Match`` header.  When the
existing document is valid the standard quoted-ETag comparison applies.
"""
from __future__ import annotations
import hashlib
import json
import re
import threading
from contextlib import asynccontextmanager
from importlib.resources import files
from pathlib import Path
from typing import Any
from fastapi import Body, Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
import yaml
from . import __version__
from .auth import AllowAllAuthorizer, Authorizer, Scope, require
from .archive import ArchiveLimits, resolve_limits
from .catalog import CatalogSnapshot, scan
from .content import response as resource_response
from .mapping import load, save, validate_document
from .resource_tree import ResourceView, validate_tree
from .resource_listing import NO_STORE, dav_error, listing, propfind
from .hashes import HASH_ALGORITHMS, HashError, compute_hash, hash_profile
from .mapping import safe_path
from .sources import verify_rejection

def _mapping_etag(document: dict) -> str:
    """Quoted ETag over the canonical JSON bytes of *document*."""
    payload = json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return '"' + hashlib.sha256(payload).hexdigest() + '"'


_HASH_CAPACITY = 4


class _ResourceRoute(APIRoute):
    """Opt-in resource paths include legal encoded LF characters."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.path_regex = re.compile(self.path_regex.pattern, self.path_regex.flags | re.DOTALL)


def create_app(resource_root: str | Path, data_directory: str | Path, *, authorizer: Authorizer | None = None,
               enable_autoindex: bool = False, enable_webdav: bool = False, enhanced_http: bool = False,
               resource_cache_policy: str = "no-cache", resource_cache_max_age: int = 300,
               force_download: bool = False, archive_limits: ArchiveLimits | None = None) -> FastAPI:
    limits = resolve_limits(archive_limits)
    root, data_dir = Path(resource_root).resolve(), Path(data_directory).resolve()
    if not root.is_dir(): raise ValueError("resource_root must be an existing directory")
    if not data_dir.is_dir(): raise ValueError("data_directory must be an existing directory")
    if authorizer is not None and not callable(getattr(authorizer, "authorize", None)):
        raise TypeError("authorizer must expose authorize(request, scope) -> bool")
    rfg_data_dir = data_dir / "rfg"
    if rfg_data_dir.is_symlink(): raise ValueError("data_directory/rfg must not be a symlink")
    mapping_path = rfg_data_dir / "mapping.json"
    for name, value in (("enable_autoindex", enable_autoindex), ("enable_webdav", enable_webdav),
                        ("enhanced_http", enhanced_http), ("force_download", force_download)):
        if not isinstance(value, bool):
            raise ValueError(f"{name} must be a boolean")
    if not isinstance(resource_cache_policy, str) or resource_cache_policy not in {"no-cache", "no-store", "public"}:
        raise ValueError("resource_cache_policy must be no-cache, no-store or public")
    if isinstance(resource_cache_max_age, bool) or not isinstance(resource_cache_max_age, int) or not 0 <= resource_cache_max_age <= 31536000:
        raise ValueError("resource_cache_max_age must be an integer from 0 through 31536000")
    tree_enabled = enable_autoindex or enable_webdav
    if tree_enabled:
        validate_tree(load(mapping_path))
    initial_catalog = scan(root, archive_limits=limits) if tree_enabled else CatalogSnapshot({})
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        with app.state.catalog_lock:
            app.state.catalog_snapshot = scan(root, archive_limits=limits)
        yield
    # The canonical schema supplies its own relative server. Avoid FastAPI adding
    # a mount-specific absolute server ahead of it at /openapi.json.
    app = FastAPI(title="RemappableFileGateway", version=__version__, lifespan=lifespan, root_path_in_servers=False)
    if tree_enabled or enhanced_http or force_download or resource_cache_policy != "no-cache":
        @app.exception_handler(StarletteHTTPException)
        async def resource_error(request: Request, error: StarletteHTTPException):
            response = await http_exception_handler(request, error)
            path = request.scope.get("path", "")
            prefix = request.scope.get("root_path", "").rstrip("/")
            if path.startswith(prefix + "/res/") or path == prefix + "/res":
                response.headers["Cache-Control"] = "no-store"
                if enable_webdav and error.status_code == 405:
                    response.headers["Allow"] = "GET, HEAD, OPTIONS, PROPFIND"
            return response
    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, _error: RequestValidationError) -> JSONResponse:
        """The public API treats malformed JSON as an invalid body, not a 422."""
        return JSONResponse({"detail": "invalid request body"}, status_code=400)
    app.state.root, app.state.mapping_path = root, mapping_path
    app.state.catalog_snapshot = initial_catalog
    app.state.catalog_lock = threading.Lock()
    app.state.mapping_lock = threading.Lock()
    app.state.authorizer = authorizer if authorizer is not None else AllowAllAuthorizer()
    app.state.hash_capacity = threading.BoundedSemaphore(_HASH_CAPACITY)
    def openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            packaged_schema = files("remappable_file_gateway").joinpath("openapi.yaml")
            # Wheels carry this package resource. The source checkout intentionally
            # keeps one canonical file under src/openapi/ for development and tests;
            # an unpacked sdist carries the same schema at its project root.
            if packaged_schema.is_file():
                schema_text = packaged_schema.read_text(encoding="utf-8")
            else:
                source_file = Path(__file__).resolve()
                candidates = (
                    source_file.parents[1] / "openapi.yaml",
                    source_file.parents[2] / "openapi" / "openapi.yaml",
                )
                schema_text = next(path for path in candidates if path.is_file()).read_text(encoding="utf-8")
            schema = yaml.safe_load(schema_text)
            if not isinstance(schema, dict):
                raise RuntimeError("packaged OpenAPI schema is invalid")
            app.openapi_schema = schema
        return app.openapi_schema
    app.openapi = openapi
    def mapping_snapshot() -> dict:
        try:
            document = load(mapping_path)
            if tree_enabled:
                validate_tree(document)
            return document
        except ValueError as error:
            raise HTTPException(503, "mapping file is invalid") from error
    @app.get("/api/v1/health")
    def health() -> dict[str, str]: return {"status": "ok", "product": "RemappableFileGateway"}
    @app.get("/api/v1/meta/local", dependencies=[Depends(require(Scope.META_READ))])
    def local() -> dict[str, list[dict[str, int | str]]]:
        with app.state.catalog_lock:
            snapshot = scan(root, archive_limits=limits)
            app.state.catalog_snapshot = snapshot
        return {"local_files": [{"local_path": path, "size_bytes": source.size} for path, source in snapshot.sources.items()]}
    @app.get("/api/v1/meta/map", dependencies=[Depends(require(Scope.META_READ))])
    def get_map() -> Response:
        document = mapping_snapshot()
        etag = _mapping_etag(document)
        return JSONResponse(document, headers={"ETag": etag})
    @app.put("/api/v1/meta/map", dependencies=[Depends(require(Scope.META_WRITE))])
    def put_map(request: Request, body: Any = Body(...)) -> dict:
        if_match = request.headers.get("if-match")
        with app.state.mapping_lock:
            if if_match is not None:
                try:
                    current = load(mapping_path)
                    if tree_enabled:
                        validate_tree(current)
                except ValueError:
                    # Mapping file is corrupt; allow atomic recovery
                    # regardless of the optional If-Match header.
                    pass
                else:
                    current_etag = _mapping_etag(current)
                    if if_match != current_etag:
                        raise HTTPException(status_code=412, detail="precondition failed")
            try:
                document = validate_document(body)
                if tree_enabled:
                    validate_tree(document)
                return save(mapping_path, document)
            except ValueError as error:
                raise HTTPException(400, str(error)) from error
            except OSError as error:
                raise HTTPException(400, "mapping persistence failed") from error
    @app.post("/api/v1/hashes", dependencies=[Depends(require(Scope.HASHES_COMPUTE))])
    def hash_file(body: Any = Body(...)) -> Response:
        if not isinstance(body, dict) or set(body) != {"local_path", "algorithm"}:
            raise HTTPException(400, "hash request must contain exactly local_path and algorithm")
        try:
            local_path = safe_path(body["local_path"], "local_path")
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        algorithm = body["algorithm"]
        if not isinstance(algorithm, str) or algorithm not in HASH_ALGORITHMS:
            raise HTTPException(400, "unsupported hash algorithm")
        snapshot = app.state.catalog_snapshot
        source = snapshot.sources.get(local_path)
        rejection = snapshot.rejections.get(local_path) if source is None else None
        if source is None and rejection is None:
            raise HTTPException(404, "local path is not in current catalog")
        if rejection is not None:
            try:
                verify_rejection(root, rejection)
            except HashError as error:
                detail = str(error)
                return JSONResponse({"local_path": local_path, "algorithm": algorithm, "profile": hash_profile(algorithm),
                                     "status": "failed", "value": None, "code": error.code, "detail": detail,
                                     "error": {"code": error.code, "message": detail, "retryable": True}})
            return JSONResponse({"error": {"code": "archive_policy_denied"}}, status_code=403, headers=NO_STORE)
        if not app.state.hash_capacity.acquire(blocking=False):
            return JSONResponse({"detail": "hash capacity is unavailable", "code": "capacity_exceeded"}, status_code=429, headers={"Retry-After": "1"})
        try:
            try:
                value, code = compute_hash(root, source, algorithm, limits)
                result = {"status": "succeeded", "value": value, "code": code, "detail": None, "error": None}
            except HashError as error:
                detail = str(error)
                result = {"status": "failed", "value": None, "code": error.code, "detail": detail,
                          "error": {"code": error.code, "message": detail, "retryable": error.code in {"source_stale", "changed_during_hash", "hash_failed"}}}
            except Exception:
                detail = "hash computation failed"
                result = {"status": "failed", "value": None, "code": "hash_failed", "detail": detail,
                          "error": {"code": "hash_failed", "message": detail, "retryable": True}}
            return JSONResponse({"local_path": local_path, "algorithm": algorithm, "profile": hash_profile(algorithm), **result})
        finally:
            app.state.hash_capacity.release()
    original_route_class = app.router.route_class
    if tree_enabled:
        app.router.route_class = _ResourceRoute
    @app.api_route("/res/{virtual_path:path}", methods=["GET", "HEAD"], dependencies=[Depends(require(Scope.RESOURCE_READ))])
    def resource(request: Request, virtual_path: str):
        try:
            snapshot = app.state.catalog_snapshot
            view = ResourceView(mapping_snapshot(), snapshot.sources, tree=tree_enabled,
                                rejections=snapshot.rejections, root=root)
        except HTTPException:
            return JSONResponse({"error": {"code": "content_unavailable"}}, status_code=503,
                                headers=NO_STORE if tree_enabled or enhanced_http or force_download or resource_cache_policy != "no-cache" else None)
        node = view.resolve(virtual_path) if tree_enabled else None
        if node is not None and node.collection:
            if not enable_autoindex:
                return Response(status_code=404, headers=NO_STORE)
            require(Scope.RESOURCE_LIST)(request)
            return listing(request, view, node)
        return resource_response(request, virtual_path, view, root,
                                 enhanced_http=enhanced_http, cache_policy=resource_cache_policy,
                                 cache_max_age=resource_cache_max_age, force_download=force_download,
                                  no_store_failures=tree_enabled, archive_limits=limits)
    if tree_enabled:
        # Explicit bare-root routes avoid an implicit redirect when mounted.
        @app.api_route("/res", methods=["GET", "HEAD"], dependencies=[Depends(require(Scope.RESOURCE_READ))])
        def resource_root(request: Request):
            return resource(request, "")
    if enable_webdav:
        @app.api_route("/res", methods=["OPTIONS"], dependencies=[Depends(require(Scope.RESOURCE_READ))])
        @app.api_route("/res/{virtual_path:path}", methods=["OPTIONS"], dependencies=[Depends(require(Scope.RESOURCE_READ))])
        def options(request: Request):
            return Response(status_code=204, headers={**NO_STORE, "Allow": "GET, HEAD, OPTIONS, PROPFIND"})

        def property_target(request: Request, virtual_path: str):
            try:
                snapshot = app.state.catalog_snapshot
                view = ResourceView(mapping_snapshot(), snapshot.sources, tree=True,
                                    rejections=snapshot.rejections, root=root)
            except HTTPException:
                return dav_error(503, "content-unavailable", namespace="urn:rfg")
            node = view.resolve(virtual_path)
            if node is None:
                return Response(status_code=404, headers=NO_STORE)
            if node.collection:
                require(Scope.RESOURCE_LIST)(request)
            return view, node

        @app.api_route("/res/{virtual_path:path}", methods=["PROPFIND"], dependencies=[Depends(require(Scope.RESOURCE_READ))])
        async def properties(request: Request, virtual_path: str):
            target = await run_in_threadpool(property_target, request, virtual_path)
            if isinstance(target, Response):
                return target
            return await propfind(request, *target)

        @app.api_route("/res", methods=["PROPFIND"], dependencies=[Depends(require(Scope.RESOURCE_READ))])
        async def properties_root(request: Request):
            return await properties(request, "")
    app.router.route_class = original_route_class
    return app
