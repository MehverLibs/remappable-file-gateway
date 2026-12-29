# SPDX-FileCopyrightText: 2026 Mehver (https://github.com/Mehver)
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-MITNC-1.0

"""Request-local virtual collections over mapping and catalog snapshots."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from fastapi import Request

from .catalog import ArchiveIdentity, ArchiveRejection, Source
from .sources import SourceStaleError, verify_rejection


def validate_tree(document: dict) -> None:
    paths = {entry["virtual_path"]: i for i, entry in enumerate(document["entries"])}
    for path, index in paths.items():
        if any(not (c in "\t\n\r" or 0x20 <= ord(c) <= 0xD7FF or
                    0xE000 <= ord(c) <= 0xFFFD or 0x10000 <= ord(c) <= 0x10FFFF) for c in path):
            raise ValueError(f"entries[{index}].virtual_path {path!r} is not XML 1.0 text")
        parts = path.split("/")
        for end in range(1, len(parts)):
            parent = "/".join(parts[:end])
            if parent in paths:
                raise ValueError(f"entries[{paths[parent]}].virtual_path {parent!r} conflicts with "
                                 f"entries[{index}].virtual_path {path!r}")


@dataclass(frozen=True)
class Node:
    path: str
    entry: dict | None = None
    source: Source | None = None
    rejection: ArchiveRejection | None = None

    @property
    def collection(self) -> bool:
        return self.entry is None

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1] or "/"


class ResourceView:
    def __init__(self, document: dict, sources: dict[str, Source], *, tree: bool,
                 rejections: dict[str, ArchiveRejection] | None = None, root: Path | None = None,
                 _tree_validated: bool = False):
        self.document, self.sources, self.tree = document, sources, tree
        self.rejections, self.root = rejections or {}, root
        self._policy_status: dict[ArchiveIdentity, bool] = {}
        self.nodes: dict[str, Node] = {}
        self.children: dict[str, list[Node]] = {}
        if not tree:
            return
        if not _tree_validated:
            validate_tree(document)
        self.nodes[""] = Node("")
        for entry in document["entries"]:
            path = entry["virtual_path"]
            self.nodes[path] = self._file_node(path, entry)
            parts = path.split("/")
            for end in range(1, len(parts)):
                parent = "/".join(parts[:end])
                self.nodes.setdefault(parent, Node(parent))
        for path, node in self.nodes.items():
            if path:
                parent = path.rsplit("/", 1)[0] if "/" in path else ""
                self.children.setdefault(parent, []).append(node)
        for children in self.children.values():
            children.sort(key=lambda node: (not node.collection, node.path))

    def resolve(self, path: str) -> Node | None:
        if not self.tree:
            entry = next((entry for entry in self.document["entries"] if entry["virtual_path"] == path), None)
            return self._file_node(path, entry) if entry is not None else None
        # A trailing slash denotes a collection, never a file alias.
        key = path[:-1] if path.endswith("/") else path
        node = self.nodes.get(key)
        if path.endswith("/") and node is not None and not node.collection:
            return None
        return node

    def _file_node(self, path: str, entry: dict) -> Node:
        source = self.sources.get(entry["local_path"])
        rejection = self.rejections.get(entry["local_path"]) if source is None else None
        return Node(path, entry, source, rejection)

    def policy_denied(self, node: Node) -> bool:
        """Called only after the route's read/list authorization has succeeded."""
        if node.rejection is None or self.root is None:
            return False
        identity = node.rejection.identity
        if identity not in self._policy_status:
            try:
                verify_rejection(self.root, node.rejection)
                self._policy_status[identity] = True
            except SourceStaleError:
                self._policy_status[identity] = False
        return self._policy_status[identity]


def href(request: Request, node: Node) -> str:
    prefix = request.scope.get("root_path", "").rstrip("/")
    return quote(prefix, safe="/") + "/res/" + quote(node.path, safe="/") + ("/" if node.path and node.collection else "")
