"""Request-local virtual collections over mapping and catalog snapshots."""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import quote

from fastapi import Request

from .catalog import Source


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

    @property
    def collection(self) -> bool:
        return self.entry is None

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1] or "/"


class ResourceView:
    def __init__(self, document: dict, sources: dict[str, Source], *, tree: bool):
        self.document, self.sources, self.tree = document, sources, tree
        self.nodes: dict[str, Node] = {}
        self.children: dict[str, list[Node]] = {}
        if not tree:
            return
        validate_tree(document)
        self.nodes[""] = Node("")
        for entry in document["entries"]:
            path = entry["virtual_path"]
            self.nodes[path] = Node(path, entry, sources.get(entry["local_path"]))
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
            return Node(path, entry, self.sources.get(entry["local_path"])) if entry is not None else None
        # A trailing slash denotes a collection, never a file alias.
        key = path[:-1] if path.endswith("/") else path
        node = self.nodes.get(key)
        if path.endswith("/") and node is not None and not node.collection:
            return None
        return node


def href(request: Request, node: Node) -> str:
    prefix = request.scope.get("root_path", "").rstrip("/")
    return quote(prefix, safe="/") + "/res/" + quote(node.path, safe="/") + ("/" if node.path and node.collection else "")
