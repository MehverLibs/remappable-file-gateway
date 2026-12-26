# SPDX-FileCopyrightText: 2026 Mehver (https://github.com/Mehver)
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-MITNC-1.0

"""Namespace access to the remappable-file-gateway public API."""

from remappable_file_gateway import (
    AllowAllAuthorizer, ArchiveLimits, AuthorizationDenied, Authorizer, Scope,
    __all__, __version__, create_app, require,
)
