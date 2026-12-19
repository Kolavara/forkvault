"""Change detection: walk a directory into a ``FlatTree`` (stat fast path + hash).

The stat cache uses git's "racy" rule: an entry is trusted only if its mtime is older than the
cache stamp minus a safety window, so same-size rewrites within one timestamp tick are re-hashed.
"""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from forkvault.core.cas import ObjectStore
from forkvault.core.errors import PathEscapeError
from forkvault.core.fsutil import atomic_write_bytes
from forkvault.core.hashing import TAG_BLOB, digest
from forkvault.core.models import FileMode
from forkvault.core.relpath import RULE, normalize_rel_path
from forkvault.fs.paths import check_case_collisions, symlink_target_inside
from forkvault.fs.tree import FileEntry, FlatTree
from forkvault.policy.matchers import PathSelector

RACY_WINDOW_NS: Final = 2_000_000_000
POSIX_MODES: Final = os.name == "posix"


class StatCache:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.entries: dict[str, tuple[int, int, int, str]] = {}
        self.stamp_ns = 0
        if path.is_file():
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.stamp_ns = int(raw["stamp_ns"])
            self.entries = {k: (v[0], v[1], v[2], v[3]) for k, v in raw["entries"].items()}

    def lookup(self, rel: str, st: os.stat_result) -> str | None:
        hit = self.entries.get(rel)
        if hit is None or st.st_mtime_ns >= self.stamp_ns - RACY_WINDOW_NS:
            return None
        if (st.st_size, st.st_mtime_ns, st.st_ino) != hit[:3]:
            return None
        return hit[3]

    def replace(self, entries: dict[str, tuple[int, int, int, str]]) -> None:
        self.entries = entries

    def save(self) -> None:
        stamp = self.path.with_suffix(".stamp")
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_bytes(b"")
        self.stamp_ns = stamp.stat().st_mtime_ns
        payload = {"stamp_ns": self.stamp_ns, "entries": self.entries}
        atomic_write_bytes(self.path, json.dumps(payload, sort_keys=True).encode("utf-8"))


@dataclass
class _Walk:
    base: Path
    selector: PathSelector
    prev: FlatTree
    store: ObjectStore | None
    cache: StatCache | None
    out: FlatTree
    seen: dict[str, tuple[int, int, int, str]]


def _mode_for(walk: _Walk, rel: str, st: os.stat_result) -> FileMode:
    if POSIX_MODES:
        return 0o755 if st.st_mode & stat.S_IXUSR else 0o644
    previous = walk.prev.get(rel)  # Windows: preserved from the parent state, never inferred
    return previous.mode if previous is not None and previous.mode is not None else 0o644


def _file_entry(walk: _Walk, rel: str, path: Path) -> FileEntry:
    st = path.stat(follow_symlinks=False)
    oid = walk.cache.lookup(rel, st) if walk.cache is not None else None
    if oid is None or (walk.store is not None and not walk.store.has(oid)):
        data = path.read_bytes()
        oid = walk.store.put_blob(data) if walk.store is not None else digest(TAG_BLOB, data)
    walk.seen[rel] = (st.st_size, st.st_mtime_ns, st.st_ino, oid)
    return FileEntry(kind="file", mode=_mode_for(walk, rel, st), oid=oid)


def _symlink_entry(walk: _Walk, rel: str, path: Path) -> FileEntry:
    target = symlink_target_inside(rel, str(path.readlink()))
    data = target.encode("utf-8")
    oid = walk.store.put_blob(data) if walk.store is not None else digest(TAG_BLOB, data)
    return FileEntry(kind="symlink", mode=None, oid=oid)


def _visit(walk: _Walk, entry: os.DirEntry[str], rel: str, stack: list[tuple[Path, str]]) -> None:
    if entry.is_junction():
        raise PathEscapeError("directory junctions are not supported", context={"rule_id": RULE})
    if entry.is_dir(follow_symlinks=False):
        if not walk.selector.prunes_dir(rel):
            stack.append((Path(entry.path), rel))
        return
    norm = normalize_rel_path(rel)
    if not walk.selector.selects(norm):
        return
    if entry.is_symlink():
        walk.out[norm] = _symlink_entry(walk, norm, Path(entry.path))
    elif entry.is_file(follow_symlinks=False):
        walk.out[norm] = _file_entry(walk, norm, Path(entry.path))


def scan_tree(
    base: Path,
    selector: PathSelector,
    *,
    prev: FlatTree | None = None,
    store: ObjectStore | None = None,
    cache: StatCache | None = None,
) -> FlatTree:
    """Walk ``base``; ingest changed blobs into ``store`` when given (else hash only)."""
    walk = _Walk(base, selector, prev or {}, store, cache, {}, {})
    stack: list[tuple[Path, str]] = [(base, "")]
    while stack:
        directory, rel_dir = stack.pop()
        with os.scandir(directory) as entries:
            for entry in entries:
                rel = f"{rel_dir}/{entry.name}" if rel_dir else entry.name
                _visit(walk, entry, rel, stack)
    check_case_collisions(walk.out)
    if cache is not None:
        cache.replace(walk.seen)
    return dict(sorted(walk.out.items()))


def live_entry(path: Path, rel: str) -> FileEntry | None:
    """Hash a single path (drift checks). ``None`` if absent."""
    if path.is_symlink():
        target = symlink_target_inside(rel, str(path.readlink()))
        return FileEntry("symlink", None, digest(TAG_BLOB, target.encode("utf-8")))
    if not path.is_file():
        return None
    st = path.stat()
    mode: FileMode | None = (0o755 if st.st_mode & stat.S_IXUSR else 0o644) if POSIX_MODES else None
    return FileEntry("file", mode, digest(TAG_BLOB, path.read_bytes()))


def same_content(a: FileEntry | None, b: FileEntry | None) -> bool:
    """Equality for drift checks; the exec bit is only compared where it is tracked (POSIX)."""
    if a is None or b is None:
        return a is b
    if a.kind != b.kind or a.oid != b.oid:
        return False
    return not POSIX_MODES or a.mode == b.mode
