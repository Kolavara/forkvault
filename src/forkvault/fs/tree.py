"""Flat path maps ⇄ Merkle ``Tree`` objects (ARCHITECTURE §3.1)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from forkvault.core.cas import ObjectStore
from forkvault.core.hashing import TAG_TREE, hash_obj
from forkvault.core.models import FileMode, Tree, TreeEntry


@dataclass(frozen=True)
class FileEntry:
    kind: Literal["file", "symlink"]
    mode: FileMode | None
    oid: str


FlatTree = dict[str, FileEntry]


def _group(flat: FlatTree) -> tuple[dict[str, FileEntry], dict[str, FlatTree]]:
    files: dict[str, FileEntry] = {}
    subdirs: dict[str, FlatTree] = {}
    for path, entry in flat.items():
        head, sep, rest = path.partition("/")
        if sep:
            subdirs.setdefault(head, {})[rest] = entry
        else:
            files[head] = entry
    return files, subdirs


def build_tree(flat: FlatTree, store: ObjectStore | None) -> str:
    """Write (or, with ``store=None``, only hash) the Merkle tree for ``flat``; return its id."""
    files, subdirs = _group(flat)
    entries = [TreeEntry(name=n, kind=e.kind, mode=e.mode, oid=e.oid) for n, e in files.items()]
    entries += [
        TreeEntry(name=n, kind="tree", mode=None, oid=build_tree(sub, store))
        for n, sub in subdirs.items()
    ]
    tree = Tree(entries=tuple(sorted(entries, key=lambda e: e.name)))
    if store is None:
        return hash_obj(TAG_TREE, tree)
    return store.put_model(TAG_TREE, tree)


def load_tree(store: ObjectStore, root: str, prefix: str = "") -> FlatTree:
    """Read a tree (re-hashing every tree object on the way, I-01) into a flat map."""
    tree = store.get_model(root, TAG_TREE, Tree)
    out: FlatTree = {}
    for entry in tree.entries:
        path = f"{prefix}{entry.name}"
        if entry.kind == "tree":
            out.update(load_tree(store, entry.oid, path + "/"))
        else:
            out[path] = FileEntry(kind=entry.kind, mode=entry.mode, oid=entry.oid)
    return out
