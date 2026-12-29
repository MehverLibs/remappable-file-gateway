# SPDX-FileCopyrightText: 2026 Mehver (https://github.com/Mehver)
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-MITNC-1.0

"""RemappableFileGateway: JSON mapping, in-memory catalog, and local delivery."""

__version__ = "2.0.1"

from .archive import ArchiveLimits
from ._api import create_app
from .auth import AllowAllAuthorizer, AuthorizationDenied, Authorizer, Scope, require

__all__ = ["ArchiveLimits", "create_app", "AllowAllAuthorizer", "AuthorizationDenied", "Authorizer", "Scope", "require", "__version__"]
