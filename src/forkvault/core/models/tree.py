"""Filesystem Merkle tree objects (``fv.tree.v1``) and file deltas."""

from __future__ import annotations

from typing import Literal

from pydantic import model_validator

from forkvault.core.models.base import FrozenModel, Hash, RelPath

FileMode = Literal[0o644, 0o755]


class TreeEntry(FrozenModel):
    name: str
    kind: Literal["file", "symlink", "tree"]
    mode: FileMode | None  # None for symlinks and trees
    oid: Hash


class Tree(FrozenModel):
    entries: tuple[TreeEntry, ...]  # sorted by name, unique

    @model_validator(mode="after")
    def _sorted_unique(self) -> Tree:
        names = [e.name for e in self.entries]
        if names != sorted(set(names)):
            raise ValueError("tree entries must be sorted and unique")
        return self


class FileDelta(FrozenModel):
    path: RelPath
    op: Literal["add", "modify", "delete", "mode"]
    kind: Literal["file", "symlink"]
    before: Hash | None
    after: Hash | None
    before_mode: FileMode | None
    after_mode: FileMode | None
    size_after: int | None
    binary: bool
