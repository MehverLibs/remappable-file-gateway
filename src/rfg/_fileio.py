# SPDX-FileCopyrightText: 2026 Mehver (https://github.com/Mehver)
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-MITNC-1.0

"""Opening helpers for file descriptors that callers validate before use."""

import os
from pathlib import Path
from typing import BinaryIO


def _nonblocking_opener(path: str, flags: int) -> int:
    return os.open(path, flags | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0))


def open_source(path: Path) -> BinaryIO:
    """Open without waiting on a POSIX FIFO substituted after a path check.

    Callers must still check descriptor type and identity before reading.
    Platforms without the POSIX flags use the ordinary binary-open flags.
    """
    return open(path, "rb", opener=_nonblocking_opener)
