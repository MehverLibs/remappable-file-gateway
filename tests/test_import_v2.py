# SPDX-FileCopyrightText: 2026 Mehver (https://github.com/Mehver)
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-MITNC-1.0

import importlib.util
import importlib

import pytest


def test_namespace_exports_identical_public_api():
    import remappable_file_gateway
    from mehver import rfg

    assert rfg.ArchiveLimits is remappable_file_gateway.ArchiveLimits
    assert rfg.__version__ == remappable_file_gateway.__version__
    assert set(rfg.__all__) == set(remappable_file_gateway.__all__)
    from mehver.rfg import create_app as namespace_factory
    from mehver.rfg.auth import AuthorizationDenied as namespace_denied, Scope as namespace_scope
    from remappable_file_gateway import create_app
    from remappable_file_gateway.auth import AuthorizationDenied, Scope

    assert namespace_factory is create_app
    assert namespace_denied is AuthorizationDenied
    assert namespace_scope is Scope
    for name in ("create_app", "ArchiveLimits", "AuthorizationDenied", "Scope", "Authorizer", "AllowAllAuthorizer", "require"):
        assert getattr(rfg, name) is getattr(remappable_file_gateway, name)


def test_api_submodules_are_absent():
    for name in ("remappable_file_gateway.api", "mehver.rfg.api"):
        assert importlib.util.find_spec(name) is None
        with pytest.raises(ModuleNotFoundError, match=name.replace(".", r"\.")):
            importlib.import_module(name)


def test_old_top_level_package_is_absent():
    assert importlib.util.find_spec("rfg") is None
