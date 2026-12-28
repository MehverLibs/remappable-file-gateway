# SPDX-FileCopyrightText: 2026 Mehver (https://github.com/Mehver)
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-MITNC-1.0

"""Source-state exceptions and refusal-identity validation shared by delivery and hashing."""
from __future__ import annotations

import os
from pathlib import Path
import stat

from ._fileio import open_source
from .catalog import ArchiveRejection, _identity


class HashError(Exception):
    code = "hash_failed"


class SourceStaleError(HashError):
    code = "source_stale"


class ChangedDuringHashError(HashError):
    code = "changed_during_hash"


def verify_rejection(root: Path, rejection: ArchiveRejection) -> None:
    """Validate recorded refusal identity without parsing the archive again."""
    identity = rejection.identity
    path = root / identity.relative_path
    try:
        if path.is_symlink() or not path.is_file():
            raise SourceStaleError("source is unavailable")
        path.resolve(strict=True).relative_to(root.resolve(strict=True))
        with open_source(path) as handle:
            st = os.fstat(handle.fileno())
            if not stat.S_ISREG(st.st_mode):
                raise SourceStaleError("source is unavailable")
            if (st.st_size, st.st_mtime_ns, *_identity(st)) != (
                    identity.physical_size, identity.mtime_ns, identity.device, identity.inode):
                raise SourceStaleError("source changed since scan")
            # An opened descriptor can still refer to the old container after a
            # path replacement. A current refusal requires both identities.
            if path.is_symlink():
                raise SourceStaleError("source is unavailable")
            path.resolve(strict=True).relative_to(root.resolve(strict=True))
            current = path.stat()
            if (not stat.S_ISREG(current.st_mode)
                    or (current.st_size, current.st_mtime_ns, *_identity(current)) != (
                        identity.physical_size, identity.mtime_ns, identity.device, identity.inode)):
                raise SourceStaleError("source changed since scan")
    except (OSError, ValueError) as error:
        raise SourceStaleError("source is unavailable") from error
