# SPDX-FileCopyrightText: 2026 Mehver (https://github.com/Mehver)
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-MITNC-1.0

"""Namespace access to the authorization interface."""

from remappable_file_gateway.auth import AllowAllAuthorizer, AuthorizationDenied, Authorizer, Scope, require

__all__ = ["AllowAllAuthorizer", "AuthorizationDenied", "Authorizer", "Scope", "require"]
