"""Materialize CAS states into a branch workspace (ARCHITECTURE §6.1).

Ladder for ``workspace_strategy: auto``: reflink → copy; hardlink only for ``filesystem.readonly``
paths with mode 0644, linked to a read-only CAS blob. I-12: a writable workspace file never shares
an inode with a CAS object.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from forkvault.core.cas import ObjectStore
from forkvault.core.errors import FsError
from forkvault.core.fsutil import force_unlink, make_readonly
from forkvault.fs.paths import safe_join
from forkvault.fs.reflink import try_reflink
from forkvault.fs.scanner import POSIX_MODES
from forkvault.fs.tree import FileEntry, FlatTree

Strategy = Literal["auto", "reflink", "copy"]


class Materializer:
    def __init__(
        self, store: ObjectStore, strategy: Strategy, is_readonly: Callable[[str], bool]
    ) -> None:
        self._store = store
        self._strategy = strategy
        self._is_readonly = is_readonly

    # ------------------------------------------------------------------ writes
    def write(self, base: Path, rel: str, entry: FileEntry) -> None:
        dest = safe_join(base, rel)
        if dest.is_symlink() or dest.exists():
            self.remove(base, rel, None)  # may prune now-empty parents, so mkdir afterwards
        dest.parent.mkdir(parents=True, exist_ok=True)
        data = self._store.get_blob(entry.oid)  # re-hash on read (I-01)
        if entry.kind == "symlink":
            try:
                dest.symlink_to(data.decode("utf-8"))
            except OSError as exc:
                raise FsError(
                    "cannot create symlink (insufficient privilege?)",
                    code="FV-FS-006",
                    context={"path": rel},
                ) from exc
            return
        if self._hardlink(rel, entry, dest):
            return
        if not self._reflink(entry, dest):
            dest.write_bytes(data)
        if POSIX_MODES:
            dest.chmod(entry.mode or 0o644)

    def _hardlink(self, rel: str, entry: FileEntry, dest: Path) -> bool:
        if self._strategy != "auto" or entry.mode != 0o644 or not self._is_readonly(rel):
            return False
        try:
            os.link(self._store.path_of(entry.oid), dest)
        except OSError:
            return False  # cross-device or unsupported: fall back to a private copy
        return True

    def _reflink(self, entry: FileEntry, dest: Path) -> bool:
        if self._strategy == "copy":
            return False
        cloned = try_reflink(self._store.path_of(entry.oid), dest)
        if cloned:
            dest.chmod(0o644)  # the clone inherits the CAS object's read-only bits
        elif self._strategy == "reflink":
            raise FsError(
                "workspace_strategy=reflink but this filesystem cannot clone",
                code="FV-FS-007",
            )
        return cloned

    # ------------------------------------------------------------------ removals
    def remove(self, base: Path, rel: str, entry: FileEntry | None) -> None:
        path = safe_join(base, rel)
        if not (path.is_symlink() or path.exists()):
            return
        shared = not path.is_symlink() and path.stat().st_nlink > 1
        force_unlink(path)
        if shared and entry is not None:
            blob = self._store.path_of(entry.oid)
            if blob.exists():
                make_readonly(blob)  # clearing the attribute on Windows touched the shared inode
        _prune_empty_dirs(base, path.parent)

    def sync(self, base: Path, current: FlatTree, target: FlatTree) -> None:
        """Converge ``base`` from ``current`` to ``target`` touching only differing paths."""
        for rel in sorted(set(current) - set(target), reverse=True):
            self.remove(base, rel, current[rel])
        for rel, entry in target.items():
            if current.get(rel) != entry:
                self.remove(base, rel, current.get(rel))
                self.write(base, rel, entry)

    def remove_tree(self, base: Path, flat: FlatTree) -> None:
        for rel, entry in flat.items():
            self.remove(base, rel, entry)


def _prune_empty_dirs(base: Path, directory: Path) -> None:
    root = base.resolve()
    current = directory
    while current.is_dir() and current.resolve() != root and current.resolve().is_relative_to(root):
        if any(current.iterdir()):
            return
        current.rmdir()
        current = current.parent
