"""Commit-time apply to the live project root (ARCHITECTURE §6.1, §8). I-09 choke point.

PREPARE: drift check, then write ``<target>.fvtmp-<commit>`` next to each target (fsync, verify).
FINALIZE: ``os.replace`` each temp (Windows sharing violations retried with bounded backoff),
then deletes. ABORT: remove temps. RECOVER: converge idempotently (live == head ⇒ skip).
"""

from __future__ import annotations

import contextlib
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from forkvault.core.cas import ObjectStore
from forkvault.core.errors import DriftDetectedError, FsError
from forkvault.core.fsutil import force_unlink
from forkvault.core.surface import PreparedSurface
from forkvault.fs.paths import safe_join
from forkvault.fs.scanner import POSIX_MODES, live_entry, same_content, scan_tree
from forkvault.fs.tree import FileEntry, FlatTree
from forkvault.policy.matchers import PathSelector

REPLACE_ATTEMPTS: Final = 6
REPLACE_BACKOFF_S: Final = 0.05


@dataclass
class FsPrepared(PreparedSurface):
    writes: list[tuple[Path, Path]] = field(default_factory=list)  # (temp, dest)
    deletes: list[Path] = field(default_factory=list)
    created_dirs: list[Path] = field(default_factory=list)


def temp_name(dest: Path, commit_id: str) -> Path:
    return dest.with_name(f"{dest.name}.fvtmp-{commit_id[-12:]}")


@dataclass(frozen=True)
class LiveTree:
    root: Path
    selector: PathSelector
    store: ObjectStore


def touched_paths(base: FlatTree, head: FlatTree) -> list[str]:
    return sorted(p for p in set(base) | set(head) if base.get(p) != head.get(p))


def check_drift(live: LiveTree, base: FlatTree, paths: list[str], *, full: bool) -> None:
    """Touched (default) or full drift check: live must still equal the baseline."""
    if full:
        current = scan_tree(live.root, live.selector, prev=base)
        candidates = sorted(set(current) | set(base))
        drifted = [p for p in candidates if not same_content(current.get(p), base.get(p))]
    else:
        drifted = [
            p
            for p in paths
            if not same_content(live_entry(safe_join(live.root, p), p), base.get(p))
        ]
    if drifted:
        raise DriftDetectedError(
            "live files changed since the baseline", context={"surface": "fs", "paths": drifted}
        )


def _mkdirs(directory: Path, created: list[Path]) -> None:
    missing: list[Path] = []
    probe = directory
    while not probe.exists():
        missing.append(probe)
        probe = probe.parent
    for path in reversed(missing):
        path.mkdir()
        created.append(path)


def _write_temp(store: ObjectStore, entry: FileEntry, tmp: Path) -> None:
    data = store.get_blob(entry.oid)  # re-hash on read: never apply a corrupted object
    if tmp.is_symlink() or tmp.exists():
        force_unlink(tmp)
    if entry.kind == "symlink":
        tmp.symlink_to(data.decode("utf-8"))
        return
    with tmp.open("wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    if POSIX_MODES:
        tmp.chmod(entry.mode or 0o644)


def prepare(live: LiveTree, commit_id: str, base: FlatTree, head: FlatTree) -> FsPrepared:
    paths = touched_paths(base, head)
    prepared = FsPrepared(surface="fs", commit_id=commit_id, touched=paths)
    try:
        for rel in paths:
            dest = safe_join(live.root, rel)
            entry = head.get(rel)
            if entry is None:
                prepared.deletes.append(dest)
                continue
            _mkdirs(dest.parent, prepared.created_dirs)
            tmp = temp_name(dest, commit_id)
            prepared.writes.append((tmp, dest))
            _write_temp(live.store, entry, tmp)
    except BaseException:
        abort(prepared)
        raise
    return prepared


def _replace_with_retry(tmp: Path, dest: Path) -> None:
    for attempt in range(REPLACE_ATTEMPTS):
        try:
            tmp.replace(dest)
        except PermissionError as exc:
            if attempt == REPLACE_ATTEMPTS - 1:
                raise FsError(
                    "cannot replace live file (sharing violation?)",
                    code="FV-FS-008",
                    context={"path": dest.name},
                ) from exc
            time.sleep(REPLACE_BACKOFF_S * (2**attempt))
        else:
            return


def finalize(prepared: FsPrepared) -> None:
    for tmp, dest in prepared.writes:
        _replace_with_retry(tmp, dest)
    for dest in prepared.deletes:
        if dest.is_symlink() or dest.exists():
            force_unlink(dest)
        _prune(dest.parent)


def abort(prepared: FsPrepared) -> None:
    for tmp, _ in prepared.writes:
        if tmp.is_symlink() or tmp.exists():
            force_unlink(tmp)
    for directory in reversed(prepared.created_dirs):
        if directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()


def _prune(directory: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        while directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()
            directory = directory.parent


def recover(live: LiveTree, commit_id: str, base: FlatTree, head: FlatTree, *, redo: bool) -> None:
    """Crash recovery. ``redo=False``: drop temps. ``redo=True``: converge live to ``head``."""
    for rel in touched_paths(base, head):
        dest = safe_join(live.root, rel)
        tmp = temp_name(dest, commit_id)
        if not redo or same_content(live_entry(dest, rel), head.get(rel)):
            if tmp.is_symlink() or tmp.exists():
                force_unlink(tmp)
            continue
        if not same_content(live_entry(dest, rel), base.get(rel)) and not tmp.exists():
            raise DriftDetectedError(
                "live file diverged during an interrupted commit",
                context={"surface": "fs", "paths": [rel]},
            )
        entry = head.get(rel)
        if entry is None:
            force_unlink(dest)
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        _write_temp(live.store, entry, tmp)
        _replace_with_retry(tmp, dest)
