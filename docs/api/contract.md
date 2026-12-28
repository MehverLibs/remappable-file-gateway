# RFG API v1 companion

## Optional read-only resource integrations

`create_app(resource_root, data_directory, *, authorizer=None,
enable_autoindex=False, enable_webdav=False, enhanced_http=False,
resource_cache_policy="no-cache", resource_cache_max_age=300,
force_download=False, archive_limits=None)` keeps these integrations opt-in.
The archive policy is described below. The cache
policy is exactly `no-cache`, `no-store`, or `public`; TTL is an integer (not a
boolean) from 0 through 31536000, used only by explicit public policy as
`public, max-age=N`. Public caching is an explicit deployment decision: do not
use it for private or user-specific content. No arbitrary header strings are
accepted. Cache policy applies to successful file delivery and related 304.
Collection responses and DAV discovery use `no-store`. Resource failures use
`no-store` when a tree integration, enhanced HTTP, forced download, or a
non-default cache policy is enabled. Archive policy refusals always use
`no-store`; configuring only archive limits does not change legacy cache
headers for other failures. `force_download` sets a
safe Content-Disposition using only the virtual basename. Settings are per app,
independent and apply equally to ordinary files and ZIP members.

For eligible sources, enhanced_http changes conditional branches: If-None-Match accepts
lists, weak tags and wildcard, before Range. If-Range requires a matching
strong ETag; weak tags, dates and mismatches cause a full response. HEAD ignores
Range only in this mode. No Last-Modified is emitted. ETags remain snapshot facts,
not immutable versions. The default retains exact-only validation and HEAD Range.

All additions live at `/res` and `/res/{virtual_path}`. enable_autoindex renders
simple server-side HTML for root and implicit collections, with parent, direct
child collections, files and available catalog sizes. It never executes an
index file or embeds previews. File GET remains the original bytes. Links and
DAV hrefs include the host's mount/root_path and percent-encode virtual segments.
Resource URL parameters permit one trailing slash for a collection; mapping keys
still forbid trailing slashes. Root collections use the separate `/res` and
`/res/` paths. Safe path validation applies across line breaks without banning
otherwise legal CR/LF characters. Enabled resource integrations route encoded
line breaks without changing the default legacy route behavior. DAV XML emits
carriage returns as character references so XML line-ending normalization does
not change display names; byte budgets account for these serialized references.
No directory JSON API, browse/dav alias tree or metadata HTML is provided.

enable_webdav independently enables OPTIONS and PROPFIND at these same URLs.
OPTIONS returns Allow: GET, HEAD, OPTIONS, PROPFIND. This is a read-only subset,
not a claim of DAV class 1/2 compliance. No write/lock methods are added. PROPFIND
accepts Depth 0/1; absent or infinity Depth returns 403 with
DAV:propfind-finite-depth, other values 400. Empty body means allprop; allprop,
propname and explicit prop are supported. Properties are grouped by HTTP status
in a 207 XML multistatus. Unknown properties are 404 propstat. displayname and
resourcetype exist on all nodes; getcontentlength, getcontenttype and getetag are
file properties. Unavailable file facts have 503 propstat. Collection sizes and
timestamps are not synthesized. Ghost mappings remain visible and legal; file
delivery remains 503 when the source is unavailable.

Known archive-policy refusals use 403 propstat for getcontentlength and getetag,
with `{urn:rfg}archive-policy-denied` inside the DAV error element. Virtual
displayname, resourcetype and the filename-derived getcontenttype remain queryable;
propname enumerates names without fetching their values. HTML collections label
these files `forbidden` instead of showing a size. A collection still returns
200 HTML or 207 DAV, not a whole-collection 403. Refusal identities are checked
after authorization; a changed or missing container instead makes its facts
unavailable (503 propstat, HTML `unavailable`).

XML requests are bounded while reading to 65536 bytes; DTDs and entities,
including UTF-16 declarations, are forbidden. At most 128 requested properties,
256 XML elements and 16 levels are accepted; excess is 413, malformed selectors
are 400. A collection response allows at most 10000 nodes (including the target
for DAV); overflow fails the whole request with 503, no partial listing. DAV uses
an XML error with `{urn:rfg}collection-limit`, not a misleading 507 storage error.
HTML and DAV also have an 8 MiB representation budget, checked before any
successful body is sent. DAV accounts each response with its namespace overhead
conservatively; exceeding the byte budget uses the same whole-request 503 error.

Every resource method requires resource:read. HTML collections and collection
PROPFIND additionally require resource:list. This authorizes a collection and
the children returned by that request; it is not per-entry ACL filtering.
Neither representation discloses local_path. For example a host policy may grant
`scope in {Scope.RESOURCE_READ, Scope.RESOURCE_LIST}` to a trusted browsing role,
while omitting RESOURCE_LIST for a download-only role. Both integrations remain
off by default (root 404 and additional methods 405).

Enabling either integration synchronously validates the current mapping before
create_app returns and scans an initial catalog, so mounting the app does not
depend on propagation of a child lifespan or a management request. Invalid
documents raise ValueError; tree errors identify entries and virtual paths.
Virtual file `a` cannot coexist with `a/b`; virtual paths must be representable
in XML 1.0. Validation never requires source existence and never rewrites data.
The same tree rule applies before PUT persistence and on every mapping read,
including external edits. Invalid runtime mappings return 503 and a valid PUT
can recover them. With both integrations off the old permissive key set and
corrupt-mapping recovery remain unchanged. Catalogs are not scanned on browse;
the normal lifespan and explicit meta/local refresh retain their roles.

## Status and scope

This is the normative companion to [`openapi.yaml`](../../src/openapi/openapi.yaml), the canonical machine-readable API schema. It specifies the v1 management API and unversioned readable virtual resources, including the optional integrations above. The package implements this contract. The optional `example/` host is non-normative and does not extend it: its UI workflow, container files, environment variables, and Windows tools are not API v1 behavior.

**Terms.** A *resource root* is the deployment-selected local directory. A *catalog* is its safe, ephemeral scan. A *local path* identifies a catalogued ordinary file or `.rfg.zip` archive member. A *virtual path* is the public mapping key. A *mapping* is the `{"entries":[...]}` document persisted by an embedding host through the package.

## General and path rules

Management API bodies are JSON; resources may be binary, optional HTML or DAV XML. API v1 does not standardize an authorization wire protocol or token header. Deployments decide how to grant `meta:read`, `meta:write`, `hashes:compute`, `resource:read`, and optional `resource:list`; a denied operation returns 403. Health is not scope-protected by the package factory.

Paths are non-empty POSIX-relative strings: no leading `/`, backslash, NUL, empty segment, `.` or `..`. `.rfg.zip` archive members are logical paths such as `archive.rfg.zip!/member/path`; clients must treat all paths as opaque values and must not infer host paths.

Most runtime validation errors use `{"detail": string}`. This is not a universal error envelope: hash computation failures are successful HTTP 200 terminal results with a structured `error`, and resource errors may be empty or have a documented JSON body.

## Catalog and mapping lifecycle

`GET /api/v1/meta/local` scans the resource root and replaces the in-memory catalog snapshot. Hash and resource requests use that snapshot; they do not scan on demand. The response lists safe ordinary files and safe members of designated `.rfg.zip` archives. Unsafe/unreadable entries are omitted.

### `.rfg.zip` is a catalog type, not a generic ZIP detector

The file name suffix, compared case-insensitively, selects the behavior. A file named `package.rfg.zip` is opened as a ZIP archive during catalog scanning. Its container is not a local-file record; each eligible member becomes a record such as `package.rfg.zip!/images/logo.png`. A corrupt archive or an archive with no eligible members contributes no ordinary container record.

Any other file name is an ordinary file, including `package.zip`, `package.tar`, or a ZIP-formatted file with no `.rfg.zip` suffix. It is catalogued once at its own path, is delivered as raw bytes, and is never expanded, inspected for ZIP safety, or assigned `!/member` paths. `size_bytes` is the physical file size for an ordinary entry and the uncompressed member size for an `.rfg.zip` member.

For `.rfg.zip` members, unsafe paths, directories, encrypted members, symlinks,
duplicate member names and malformed size metadata are excluded independently of
resource policy. A positive uncompressed size with zero compressed size is invalid;
a truly empty member remains eligible. Raising resource limits cannot disable
these structural checks, source identity validation or ZIP read safety.

### Host-instance archive limits

The public Python configuration is `from remappable_file_gateway import ArchiveLimits`, passed as the
optional keyword `create_app(..., archive_limits=ArchiveLimits(...))`. This frozen
value has four fields:

| Field | Default | Validation |
| --- | --- | --- |
| `max_member_bytes` | 1073741824 (1 GiB uncompressed) | positive integer |
| `max_total_bytes` | 10737418240 (10 GiB uncompressed per archive) | positive integer |
| `max_entries` | 10000 (all ZIP entries, including directory entries) | positive integer |
| `max_compression_ratio` | 200 (uncompressed/compressed member bytes) | finite positive integer or float |

Booleans are rejected. Wrong types raise TypeError and invalid numeric values
raise ValueError before the app is returned. `archive_limits=None` selects these
defaults; individual fields do not accept None or zero as a bypass. The instance
captures a validated immutable copy. There is no global switch, HTTP parameter,
mapping property or runtime mutation API for this policy. Limits are inclusive:
only a value above a ceiling is refused. Entry/total ceilings exclude the entire
archive; member/ratio ceilings exclude only that member. The total is the sum of
all ZIP entry uncompressed sizes. These settings do not apply to opaque ordinary
files and do not affect Pillow pixel protection, DAV bounds or hash concurrency.

The snapshot keeps exact refusal evidence only for existing structurally safe
members that can be opened on the scanner's same verified container handle.
This probe checks local-header/read preparation without reading or decompressing
member payloads; it is not a full payload integrity check. Unsupported compression
or inconsistent local headers cannot produce policy refusal evidence. It never
infers a refusal from an archive path prefix or an absent member.
The scanner attempts at most 10,000 of these member-header probes per archive per
scan, independently of ArchiveLimits. Successful and failed attempts both consume
this fixed work budget; structural exclusions and accepted members do not. Once
exhausted, further unverified members have no refusal evidence, while later
otherwise eligible members can still be accepted. Thus an unverified mapped member
returns GET/HEAD 503, an unknown hash catalog path remains 404, and DAV facts are
unavailable rather than forbidden. Verified refusals retain 403. This bounds only
the added header probes, not ZipFile's central-directory parsing memory or total
scan CPU work.
Such members are omitted from meta/local but may still be referenced by a legal
mapping. An available ordinary file with a colliding `!/` logical path takes
precedence over archive refusal evidence. Requests check the recorded container
identity without rescanning the archive. Changed or missing containers invalidate
the refusal until an explicit catalog refresh establishes new facts.
The identity check also rechecks the path after opening its handle, so a handle to
an old container alone is not sufficient evidence for a current 403.

The catalog has no revision or persistence, so a client should refresh it before mapping or hashing after source changes.

The mapping is exactly `{ "entries": [...] }`. Every entry requires unique `virtual_path` and unique `local_path`; only the optional metadata fields listed in OpenAPI are allowed. Optional `size_bytes` is non-negative or null; optional hash fields are non-empty strings or null. PUT validates, normalizes, and atomically replaces the entire document; it does not require that a local path currently exists in the catalog.

GET mapping returns a quoted ETag over canonical JSON. Send that exact value as `If-Match` to avoid overwriting a changed valid mapping; mismatch is 412. Omitting it is last-write-wins. Read/compare/write is serialized only inside one process. A corrupt mapping yields 503 on GET; a valid PUT can atomically recover it even with `If-Match` present.

## Hashes

POST `/api/v1/hashes` accepts **exactly** `local_path` and `algorithm`. Algorithms are `crc32`, `md5`, `sha256`, `ahash`, `dhash`, and `phash`. CRC32 for a ZIP member of a designated `.rfg.zip` archive is reused from its validated ZIP metadata (`code: reused`); otherwise values are computed. Thus an ordinary `package.zip` receives a raw-byte CRC32 with `code: computed`, while `package.rfg.zip!/member` can receive `code: reused`. Image hashes use profile `imagehash-8-v1`; non-image algorithms have a null profile.

Accepted requests return 200 in a terminal `succeeded` or `failed` state. A failure has `value: null` and `error: {code,message,retryable}`; retryability is only advisory. Bad input is 400, an absent snapshot path is 404, and denied access is 403. The capacity semaphore has a fixed conservative capacity of 4. When full, no work starts: 429 includes `Retry-After: 1`.

A known, current archive-policy refusal returns HTTP 403 with
`{"error":{"code":"archive_policy_denied"}}` and Cache-Control: no-store before
work is accepted. If that refusal's container identity has become stale, the
response is instead the existing HTTP 200 terminal `failed` result with
`source_stale` and `retryable: true`. Existing source_stale/changed_during_hash
computation failures are not converted to HTTP 503. Unknown paths remain 404.
CRC metadata reuse, byte hashes and image hashing all use the same instance policy.
Hashing uses a single open handle checked with `fstat` before and after reading,
with checks that the path still matches the catalog. For ZIP sources, metadata
validation and member reads share that container handle; CRC reuse reads only
validated metadata, not member payloads. A mismatch detected before processing
is `source_stale`; a change detected after processing is `changed_during_hash`.
Both remain HTTP 200 terminal failures, with handles closed on failure or when
the consumer closes the streaming generator. These checks cannot guarantee
detection of transient changes that leave both path and handle checks unchanged.

Image hashing captures Pillow's current default when `remappable_file_gateway.hashes` first imports. RFG does not mutate Pillow on import, temporarily restores its process-global setting after each locked open, and provides no HTTP or factory parameter to override this limit. Images over it return the terminal, non-retryable `image_too_large` failure code.

## Resource delivery

The following delivery defaults are preserved unless the corresponding optional
settings described above are explicitly enabled. Listings use catalog snapshot
facts; they do not promise that a source has remained unchanged since the scan.

GET and HEAD `/res/{virtual_path}` expose only a mapped source that exists in the current catalog snapshot. Responses provide `ETag`, `Cache-Control: no-cache`, `Accept-Ranges: bytes`, and `X-Content-Type-Options: nosniff`; content type is inferred from the virtual path or is `application/octet-stream`. Exact `If-None-Match` produces 304 before range processing. One byte range is supported and yields 206; malformed, multiple, or unsatisfiable ranges yield 416 with `Content-Range: bytes */<total>`. HEAD has the same status and headers, no body.

An unmapped virtual path is 404 with an empty body. Missing/stale snapshot sources or source preparation failures are 503 (usually empty); an unreadable mapping returns the documented `content_unavailable` JSON body. ETags are snapshot/source facts, not immutable content-version promises.

A mapped member with exact, structurally safe refusal evidence and a matching
container identity returns HTTP 403 with
`{"error":{"code":"archive_policy_denied"}}`; HEAD has no body. Both use
Cache-Control: no-store and omit successful-file ETag, Range and Disposition
headers. Authorization precedes source diagnostics; refusal precedes 304/206/416
handling, so conditional and Range headers cannot bypass it. A stale refusal,
unknown member, structurally invalid member or unreadable archive remains 503,
not a guessed policy refusal. GET policy errors do not use 406, 413 or 415. DAV
request-body 413 and finite-Depth 403 keep their independent existing meanings.

## Consistency, capacity, and security limits

The package factory keeps catalog, locks, and hash capacity in process. It has no distributed coordination, durable catalog revision, cross-process mapping lock, or multi-node consistency guarantee. Source identity is checked while hashing/delivering where possible, so races can produce terminal hash failures or 503 rather than serving a newly changed source. ZIP scanning, hashing, and delivery share the captured host-instance archive policy and skip structurally unsafe entries. Numeric defaults are deployment resource ceilings, not fixed HTTP protocol limits.

Embedding hosts are responsible for startup, path configuration, UI hosting, authentication/authorization integration, TLS, network exposure, CORS policy, tenant isolation, quotas, logging, backups, and data retention. The package has no standardized auth protocol and no CORS configuration. It is intentionally local and in-process, without multi-tenant or hosted-service capabilities.

## Non-goals

This API does not define user management, token issuance, object uploads, database/query APIs, background job polling, catalog revisions, multi-range responses, or a generic error envelope. Application UI routes and server startup are not part of public API v1; optional resource HTML is specified above.

## Implementation notes (informative)

This section documents package reliability measures. It is explanatory only: the implementation does not add API v1 fields, routes, authorization headers, or persistence semantics beyond the contract above.

### Package reliability measures

- The factory owns only `<data_directory>/rfg/mapping.json`. A missing `rfg/` reads as an empty mapping and is created only by a valid mapping PUT. It rejects symbolic links for `rfg/` and the mapping file so state cannot escape the selected data root. A host may use unrelated data paths independently.
- Catalog scans skip symlinks and unsafe local paths, walk directories without following links, and keep an ephemeral, in-memory snapshot. Archive members receive the additional `.rfg.zip` checks described above.
- Mapping replacement validates the exact document shape, enforces one-to-one `virtual_path` and `local_path` values, writes a temporary file, fsyncs it, and atomically replaces `rfg/mapping.json`. GET supplies a canonical-document ETag; callers needing conflict detection should send it back in `If-Match`.
- Hash and delivery work verify source identity from the catalog before use. Streamed hash algorithms verify again after streaming, so a changed source becomes an explicit terminal failure rather than a silently mixed result. For resource GET and HEAD responses that select content (200 or 206), the factory prepares and validates the source before successful response headers are sent; preparation failure becomes 503 instead of a partial response. For eligible sources, conditional 304 and invalid-range 416 responses are decided from catalog facts without opening the source. Recorded policy refusals are checked before either branch and are valid only while container identity matches.
- Resource bodies stream in bounded chunks. The response owns pre-opened ordinary-file or ZIP handles and closes them in its ASGI lifecycle finally, including disconnects, failed response-start sends and cancellation before the first body iteration. Generator cleanup also closes handles during normal iteration; correctness does not depend on background tasks or garbage collection. Image hashing spools payloads to disk beyond its memory threshold, serializes large decodes, and reports decoder, storage, and resource failures as terminal hash results rather than crashing the request.
- Hash capacity is a non-blocking, in-process semaphore. It protects the factory from accepting unbounded work but is neither a distributed queue nor durable job system.
