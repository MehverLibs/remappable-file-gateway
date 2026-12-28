# RemappableFileGateway

<a href='https://opensource.org/license/bsd-3-clause'><img src="https://img.shields.io/badge/License-BSD--3--Clause-blue.svg" alt=""/></a>
<a href='https://github.com/the-shop/mitnc'><img src="https://img.shields.io/badge/License-MITNC--1.0-red.svg" alt=""/></a>
<a href='https://github.com/MehverLibs/remappable-file-gateway/actions/workflows/release.yml'><img src="https://img.shields.io/github/actions/workflow/status/MehverLibs/remappable-file-gateway/release.yml?label=CI%2FCD" alt="CI/CD"/></a>
<br/>
<a href='https://github.com/MehverLibs/remappable-file-gateway'><img src="https://img.shields.io/badge/-GitHub-3A3A3A?style=flat&amp;logo=GitHub&amp;logoColor=white" referrerpolicy="no-referrer" alt="GitHub"></a>
<a href='https://pypi.org/project/remappable-file-gateway/'><img src="https://img.shields.io/badge/-PyPI-006DAD?style=flat&amp;logo=PyPI&amp;logoColor=white" referrerpolicy="no-referrer" alt="PyPI"></a>

RemappableFileGateway is a Python package for serving local files through virtual URLs. Mount it in a FastAPI application to manage file mappings through a versioned API and serve mapped resources under `/res`. Optional directory pages and read-only WebDAV discovery let users browse those resources without adding file-management or write operations. Each application instance can configure limits on `.rfg.zip` members and archives; path and archive safety checks remain mandatory.

`example/` is a copyable standalone starter with a fixed published Wheel dependency. `example/wheel-example-bridge/` contains optional local Wheel tooling: one script builds from this repository, while explicit-artifact helpers also work after copying the starter.

The documented `remappable_file_gateway.create_app` factory and API v1 contract are the supported integration surface. Hosts must not depend on `app.state`, package-private modules, example environment variables, or example UI behavior.

## Usage

Since 2.0.0, choose one installation name; the aliases install the same pinned main package. `mehver.rfg` and `mehver-rfg` are equivalent PyPI names.

```sh
python -m pip install remappable-file-gateway
python -m pip install rfg
python -m pip install mehver-rfg  # equivalent: mehver.rfg
```

Use either import path:

```python
import remappable_file_gateway
# or
import mehver.rfg
```

Mount the gateway at `/rfg` in a FastAPI app:

```python
from fastapi import FastAPI
import mehver.rfg

host_app = FastAPI()
rfg_app = mehver.rfg.create_app("./library", "./data")
host_app.mount("/rfg", rfg_app)
```

## Upgrading to v2.x.x

Keep installing `remappable-file-gateway`. Both `remappable_file_gateway` and
`mehver.rfg` expose the same Python API. The HTTP API stays at v1.

| v1.x.x import | v2.x.x import |
| --- | --- |
| `import rfg` | `from mehver import rfg` |
| `from rfg.api import create_app` | `from remappable_file_gateway import create_app` or `from mehver.rfg import create_app` |
| `from rfg.auth import AuthorizationDenied, Scope` | `from remappable_file_gateway import AuthorizationDenied, Scope` or `from mehver.rfg import AuthorizationDenied, Scope` |

If you used `import rfg.api`, switch to `from mehver import rfg` and call
`rfg.create_app(...)` instead of `rfg.api.create_app(...)`. Neither new package
provides an `.api` submodule.

## Integration Overview

The Wheel is installed into the business backend and mounted on its FastAPI host. The host supplies filesystem paths and authorization, while the mounted RFG application exposes its versioned API and mapped resources to the business frontend.

<picture>
  <source srcset="https://raw.githubusercontent.com/MehverLibs/remappable-file-gateway/main/docs/rfg-integration-architecture.svg" type="image/svg+xml">
  <img src="https://raw.githubusercontent.com/MehverLibs/remappable-file-gateway/main/docs/rfg-integration-architecture.jpg" alt="RFG Wheel integration architecture">
</picture>

- [OpenAPI 3.2 schema](src/openapi/openapi.yaml)
- [API companion](docs/api/contract.md)
- [Standalone example](example/README.md)

## Layout

```text
docs/api/          Normative HTTP API companion
src/openapi/       Canonical OpenAPI 3.2 schema
src/fastapi/       RFG package source, aliases, and build metadata
  aliases/         Metadata-only installation alias projects
tests/fastapi/     Core library tests
example/           Copyable standalone example starter
  backend/         Example host
  frontend/        Reference frontend
  tests/           Reference-host tests
  wheel-example-bridge/ Optional local Wheel verification tools
pytest.ini         Root pytest configuration
```

## Wheel Distribution

Build a wheel from the repository root:

```sh
rm -f dist/remappable_file_gateway-*.whl
python -m pip wheel --no-deps --wheel-dir dist src/fastapi
```

The wheel is written to `dist/`. Its dependencies are intentionally not bundled; they are resolved when the downstream application installs the wheel.

Install a locally built wheel with:

```sh
python -m pip install dist/remappable_file_gateway-*.whl
```

A downstream application can lock the package to an exact version in its own dependency file, for example:

```text
remappable-file-gateway==2.0.0
```

This repository can be configured for public PyPI publishing when its release process is ready; it does not imply that every fork or deployment is published there.

## Verification

No workflow runs on `push`, pull request, or a schedule. The Core and Example workflows are purely manual: in GitHub, open **Actions**, select a workflow, and use **Run workflow**. The release workflow also runs its full gate when a GitHub Release is published.

| Workflow | Run when | What it verifies |
| --- | --- | --- |
| `Core Wheel Verification` | before pushing a core-library change | Wheel contents and installed-Wheel core tests on Python 3.10 and 3.14 |
| `Example Reference Verification` | after changing `example/`, or when validating the starter | Example backend, frontend, local-Wheel Docker image, and Windows bridge |
| `Release Verification And PyPI Publishing` | manually for release readiness, or automatically when a GitHub Release is published | Core Wheel Verification on Python 3.10 through 3.14 plus every Example reference check; published releases attach the validated wheel and publish it to PyPI only after the gate passes |

`Core Wheel Verification` and `Example Reference Verification` only verify. A manual release workflow run with the default `alias: none` only verifies. Selecting `rfg` or `mehver-rfg` on the default branch instead validates and publishes only that 2.0.0 alias to PyPI, without attaching a Release asset or publishing the main package; configure its Trusted Publisher and the protected `pypi` environment first. A published GitHub Release runs the full gate first, then attaches the validated wheels and publishes to PyPI only if every check passes. The Example and release workflows consume Docker and Windows runner time, so use the release workflow rather than running every workflow by default.

For local checks, install a built Wheel and test dependencies before running the core or Example checks. Frontend checks live in `example/frontend`: `pnpm test` and `pnpm run build`.

### Updating the version

Before tagging a release, run these commands from the repository root, replacing
`OLD` and `NEW` with the current and target versions:

```sh
python .github/scripts/UpdateVersionNumber.py OLD NEW
python .github/scripts/UpdateVersionNumber.py --check NEW
```

The first command updates package metadata, `__version__`, the OpenAPI document,
dependency pins, and the version test. Include those changes in the commit you tag.
The Core and Release workflows only check versions. For a published release,
the Release workflow also checks that the tag matches `v<version>`.

### Public PyPI publishing

Before the first public release, configure a PyPI Trusted Publisher (or Pending Publisher) for the GitHub owner and repository, workflow filename `release.yml` (not its path), and environment `pypi`. Also create and protect the GitHub `pypi` environment with required reviewers before enabling publishing. See the [PyPI Trusted Publisher setup documentation](https://docs.pypi.org/trusted-publishers/adding-a-publisher/).

The `src/fastapi/pyproject.toml` version and GitHub Release tag must be the version and `v<version>`, respectively. Create and publish (not merely draft) the GitHub Release; after all tests pass, the workflow builds and publishes the wheel. This uses GitHub OIDC and needs no long-lived PyPI token or secret.

### Private index publication

The separate, optional manual mechanism for a private index remains Twine. After a private repository is prepared and the publisher is authorized, upload the built wheel using its actual URL:

```sh
python -m twine upload --repository-url <repository-url> dist/*.whl
```

Provide credentials through Twine configuration, keyring, or environment variables. Do not run the command until the target private index and its access permissions are in place.

## Embed the Package

RFG is an application factory intended to be mounted by a host FastAPI application. The host owns server startup, configuration, authentication, and application UI hosting. `remappable_file_gateway.Scope` supplies stable scope names; a policy can raise `AuthorizationDenied` to return a 403 without importing FastAPI:

```python
from pathlib import Path

from fastapi import FastAPI, Request
from remappable_file_gateway import create_app
from remappable_file_gateway import AuthorizationDenied, Scope


class HostAuthorizer:
    def authorize(self, request: Request, scope: str) -> bool:
        # Replace this with the host's authenticated identity and policy checks.
        if request.headers.get("X-Internal-User") is None:
            raise AuthorizationDenied("authenticated host user required")
        return scope in {Scope.META_READ, Scope.META_WRITE, Scope.HASHES_COMPUTE, Scope.RESOURCE_READ}


library_root = Path("/srv/library")
data_directory = Path("/var/lib/my-host")
if not library_root.is_dir():
    raise ValueError(f"library_root must be an existing resource directory: {library_root}")
data_directory.mkdir(parents=True, exist_ok=True)

rfg_app = create_app(resource_root=library_root, data_directory=data_directory, authorizer=HostAuthorizer())
host = FastAPI()
host.mount("/rfg", rfg_app)
```

Mounting changes the public routes to `/rfg/api/v1/*`, `/rfg/res/*`, and `/rfg/docs`. The package defaults to `AllowAllAuthorizer`, which is suitable only for trusted local use; a production host must pass its own permission implementation. RFG does not start Uvicorn, read environment variables, or host an application UI; optional resource index pages are described below.

### Optional resource integrations

These optional integrations remain disabled by default:

```python
rfg_app = create_app(
    resource_root=library_root, data_directory=data_directory,
    authorizer=HostAuthorizer(),
    enable_autoindex=False, enable_webdav=False,
    enhanced_http=False,
    resource_cache_policy="no-cache", resource_cache_max_age=300,
    force_download=False,
)
```

Enable `enable_autoindex` for human-readable collection HTML, or independently
`enable_webdav` for OPTIONS and Depth 0/1 PROPFIND. Both use `/res` and implicit
collections, never a separate alias or JSON directory API. Files remain original
bytes, including `index.html`; no preview or index execution is added. The host
policy must also grant `Scope.RESOURCE_LIST` to browsing roles, for example
`return scope in {Scope.RESOURCE_READ, Scope.RESOURCE_LIST}` for a trusted read-only
role. This is collection-level authorization, not per-entry ACL filtering. Neither
integration exposes local paths or claims full DAV filesystem compliance.

Enabling either validates mapping synchronously and raises ValueError on invalid
documents or file/ancestor collisions such as `a` and `a/b`; the host can catch it
before mounting. Ghost mappings are legal. PUT and external edits obey the same
rule without changing the mapping format. Enabled instances initialize their
catalog synchronously, including when mounted; no management request is needed.
Default instances retain the old catalog lifecycle: the host must arrange the
child lifespan or explicitly refresh meta/local, because mounting alone does not
guarantee child lifespan execution.

`enhanced_http` enables list/weak/wildcard If-None-Match, strong-ETag If-Range and
HEAD ignoring Range; off preserves the old exact-only and HEAD Range semantics.
`force_download` independently uses the virtual basename for attachment names.
Cache policy is exactly `no-cache`, `no-store`, or `public`; public emits
`public, max-age=N` with an integer TTL 0..31536000 (default 300). Only explicitly
public content should use public caching. Directory/DAV and new errors use
no-store. See the [companion](docs/api/contract.md) for limits and property status
rules. The canonical schema describes optional capabilities even when disabled
in an instance; documentation UI support for OpenAPI 3.2 may vary by tool version.

### Archive resource policy

Pass a frozen `ArchiveLimits` value when creating the application. Existing calls
without `archive_limits` keep the same numeric defaults:

```python
from remappable_file_gateway import ArchiveLimits
from remappable_file_gateway import create_app

rfg_app = create_app(
    resource_root=library_root, data_directory=data_directory,
    authorizer=HostAuthorizer(),
    archive_limits=ArchiveLimits(
        max_member_bytes=1024**3,           # 1 GiB uncompressed per member
        max_total_bytes=10 * 1024**3,       # 10 GiB uncompressed per archive
        max_entries=10_000,
        max_compression_ratio=200,
    ),
)
```

Byte/count fields must be positive integers; the ratio must be a finite positive
integer or float. Booleans are not numbers for these settings. Invalid types or
values raise `TypeError` or `ValueError` during configuration, before the app is
returned. `archive_limits=None` selects defaults, not an unlimited policy. The
captured settings are independent per app; they are not HTTP parameters or mapping
fields. Raising them cannot disable safe paths, symlink/encryption/duplicate-name
checks, source identity validation, or ZIP read safety. Only designated `.rfg.zip`
members are subject to these ceilings; ordinary files, including `.zip`, stay opaque.

A mapped, known safe member refused by this policy returns **403** with
`{"error":{"code":"archive_policy_denied"}}` and `Cache-Control: no-store`.
HEAD returns the same refusal without a body. Conditional and Range headers cannot
bypass it. Unknown, unsafe, missing, corrupt or changed mapped sources still return
503; unmapped URLs remain 404. A refusal is only valid while the recorded container
identity matches; requests do not rescan archives to guess why a member is absent.
The scanner verifies that each refused member can be opened on that same container
handle without reading its payload. This detects local-header/read-preparation
problems, not all payload corruption; it does not decompress rejected members.
These added member-header probes have a fixed budget of 10,000 attempts per
archive per scan, independent of `ArchiveLimits`; failed attempts count too.
Unverified members receive no policy refusal evidence (mapped GET/HEAD 503,
unknown hash path 404, DAV facts unavailable), while verified refusals retain 403.
This budget does not cap ZipFile's central-directory parsing memory or total scan
CPU work, and does not stop later otherwise eligible members from being accepted.
Refresh `/api/v1/meta/local` after source changes.

Hash policy refusals also return 403, while existing hash computation/stale-source
failures remain HTTP 200 terminal `failed` results. HTML collections still return
200 and label refused files `forbidden`, without a size; DAV still returns 207,
with 403 propstat for refused length/ETag facts and `rfg:archive-policy-denied`.
After the recorded container changes those facts become unavailable (503 propstat),
not policy refusals. Authorization is checked before source diagnostics.

Image hashing captures Pillow's current default when `remappable_file_gateway.hashes` first imports;
RFG does not change Pillow on import and temporarily restores its process-global
setting after each locked image open. `ArchiveLimits` does not change that pixel
protection, DAV request/listing bounds, hash concurrency, or filesystem operations.
The wheel packages the canonical `src/openapi/openapi.yaml` as `remappable_file_gateway/openapi.yaml`;
runtime `/openapi.json` and `/docs` use that schema.

## License

This project is released under both **`BSD 3-Clause License`** and **`MIT + NO CLAUDE License (MITNC-1.0)`**, which apply concurrently. Code may be reused with proper attribution and in compliance with both licenses.

Copyright (c) 2026 Mehver (https://github.com/Mehver). All rights reserved.

See [LICENSE](LICENSE) and [LICENSE-MITNC](LICENSE-MITNC) for the full license texts.
