# SPDX-FileCopyrightText: 2026 Mehver (https://github.com/Mehver)
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-MITNC-1.0
#
# NOTE: This script is called by CI (core and release workflows) and local release checks.

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

TARGETS = [
    ("src/fastapi/pyproject.toml", re.compile(r'^(version\s*=\s*")([^"]+)(")', re.MULTILINE)),
    ("src/fastapi/remappable_file_gateway/__init__.py", re.compile(r'^(__version__\s*=\s*")([^"]+)(")', re.MULTILINE)),
    ("src/openapi/openapi.yaml", re.compile(r'^(  version:\s*)(\S+)()', re.MULTILINE)),
    ("example/requirements.txt", re.compile(r'^(remappable-file-gateway==)([^\s#]+)()', re.MULTILINE)),
    ("README.md", re.compile(r'(remappable-file-gateway==)([0-9][0-9A-Za-z.+-]*)()')),
    ("example/README.md", re.compile(r'(remappable-file-gateway==)([0-9][0-9A-Za-z.+-]*)()')),
    ("tests/fastapi/test_openapi.py", re.compile(r'(== __version__ == ")([^"]+)(")')),
]
for alias in ("rfg", "mehver-rfg"):
    path = f"src/fastapi/aliases/{alias}/pyproject.toml"
    TARGETS.append((path, TARGETS[0][1]))
    TARGETS.append((path, re.compile(r'^(dependencies = \["remappable-file-gateway==)([^"]+)("\])$', re.MULTILINE)))


def normalize_version(value: str) -> str:
    return value[1:] if value.startswith("v") else value


def read_target(filename: str) -> str:
    return (REPO_ROOT / filename).read_text(encoding="utf-8")


def write_target(filename: str, text: str) -> None:
    (REPO_ROOT / filename).write_text(text, encoding="utf-8")


def update_version(old_version: str, new_version: str) -> int:
    old_version = normalize_version(old_version)
    new_version = normalize_version(new_version)
    changed_files = 0
    for filename, pattern in TARGETS:
        text = read_target(filename)
        changed = 0

        def replace_match(match: re.Match) -> str:
            nonlocal changed
            if match.group(2) != old_version:
                return match.group(0)
            changed += 1
            return match.group(1) + new_version + match.group(3)

        updated = pattern.sub(replace_match, text)
        if changed == 0:
            raise SystemExit(f"Version {old_version} was not found in {filename}")
        write_target(filename, updated)
        changed_files += 1
        print(f"Updated {filename}: {old_version} -> {new_version}")
    return changed_files


def check_version(expected_version: str | None) -> int:
    if expected_version is None:
        pyproject = read_target("src/fastapi/pyproject.toml")
        match = TARGETS[0][1].search(pyproject)
        if match is None:
            raise SystemExit("Could not read version from src/fastapi/pyproject.toml")
        expected_version = match.group(2)
    expected_version = normalize_version(expected_version)

    errors = []
    for filename, pattern in TARGETS:
        matches = pattern.findall(read_target(filename))
        versions = sorted({match[1] for match in matches})
        if versions != [expected_version]:
            errors.append(f"{filename}: expected {expected_version}, found {versions or 'none'}")
        else:
            print(f"OK {filename}: {expected_version}")
    if errors:
        for error in errors:
            print(f"ERROR {error}", file=sys.stderr)
        return 1
    return 0


def main() -> int:
    args = sys.argv[1:]
    if args in (["--help"], ["-h"]):
        print("Usage: UpdateVersionNumber.py [OLD NEW | --check [VERSION]]")
        return 0
    if args and args[0] == "--check":
        if len(args) not in (1, 2):
            raise SystemExit("Usage: UpdateVersionNumber.py [OLD NEW | --check [VERSION]]")
        return check_version(args[1] if len(args) == 2 else None)
    if len(args) == 2:
        update_version(args[0], args[1])
        return 0
    if len(args) == 0:
        old_version = input("Give the old version number > ")
        new_version = input("Give the new version number > ")
        update_version(old_version, new_version)
        return 0
    raise SystemExit("Usage: UpdateVersionNumber.py [OLD NEW | --check [VERSION]]")


if __name__ == "__main__":
    raise SystemExit(main())
