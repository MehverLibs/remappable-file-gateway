# SPDX-FileCopyrightText: 2026 Mehver (https://github.com/Mehver)
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-MITNC-1.0
"""Stage shared repository files into a self-contained Hatchling project."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import json
import os
import shutil
import tempfile

from hatchling.builders.sdist import SdistBuilder
from hatchling.builders.wheel import WheelBuilder

PROJECT_ROOT = Path(__file__).resolve().parent
SHARED_FILES = {
    "README.md": PROJECT_ROOT.parents[1] / "README.md",
    "LICENSE": PROJECT_ROOT.parents[1] / "LICENSE",
    "LICENSE-MITNC": PROJECT_ROOT.parents[1] / "LICENSE-MITNC",
    "openapi.yaml": PROJECT_ROOT.parents[1] / "src" / "openapi" / "openapi.yaml",
}
PROJECT_DIRS = ("remappable_file_gateway", "mehver", "aliases")


def _normalized_pyproject(*, editable: bool) -> str:
    text = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    backend = 'build-backend = "rfg_build"\n'
    backend_path = 'backend-path = ["."]\n'
    assert backend in text and backend_path in text
    text = text.replace(backend, 'build-backend = "hatchling.build"\n')
    text = text.replace(backend_path, "")
    if editable:
        dev_dirs = 'dev-mode-dirs = ["."]'
        assert dev_dirs in text
        text = text.replace(
            dev_dirs,
            f"dev-mode-dirs = [{json.dumps(str(PROJECT_ROOT), ensure_ascii=False)}]",
        )
    return text


@contextmanager
def _staged(*, editable: bool = False):
    with tempfile.TemporaryDirectory(prefix="rfg-build-") as temporary:
        stage = Path(temporary)
        for name in PROJECT_DIRS:
            shutil.copytree(
                PROJECT_ROOT / name,
                stage / name,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
        for name, source in SHARED_FILES.items():
            shutil.copyfile(source, stage / name)
        (stage / "pyproject.toml").write_text(
            _normalized_pyproject(editable=editable), encoding="utf-8"
        )
        yield stage


def get_requires_for_build_wheel(config_settings=None):
    return []


def get_requires_for_build_sdist(config_settings=None):
    return []


def get_requires_for_build_editable(config_settings=None):
    return []


def _prepare_metadata(metadata_directory, *, editable=False):
    target = Path(metadata_directory).resolve()
    target.mkdir(parents=True, exist_ok=True)
    with _staged(editable=editable) as stage:
        builder = WheelBuilder(str(stage))
        dist_info = f"{builder.artifact_project_id}.dist-info"
        directory = target / dist_info
        directory.mkdir(exist_ok=True)
        (directory / "METADATA").write_text(
            builder.config.core_metadata_constructor(builder.metadata), encoding="utf-8"
        )
        return dist_info


def prepare_metadata_for_build_wheel(metadata_directory, config_settings=None):
    return _prepare_metadata(metadata_directory)


def prepare_metadata_for_build_editable(metadata_directory, config_settings=None):
    return _prepare_metadata(metadata_directory, editable=True)


def _build_wheel(wheel_directory, *, editable=False):
    target = Path(wheel_directory).resolve()
    target.mkdir(parents=True, exist_ok=True)
    with _staged(editable=editable) as stage:
        builder = WheelBuilder(str(stage))
        versions = ["editable"] if editable else ["standard"]
        artifact = next(builder.build(directory=str(target), versions=versions))
        return os.path.basename(artifact)


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    return _build_wheel(wheel_directory)


def build_editable(wheel_directory, config_settings=None, metadata_directory=None):
    return _build_wheel(wheel_directory, editable=True)


def build_sdist(sdist_directory, config_settings=None):
    target = Path(sdist_directory).resolve()
    target.mkdir(parents=True, exist_ok=True)
    with _staged() as stage:
        builder = SdistBuilder(str(stage))
        artifact = next(builder.build(directory=str(target), versions=["standard"]))
        return os.path.basename(artifact)
