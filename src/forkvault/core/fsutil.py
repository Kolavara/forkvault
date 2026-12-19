"""Small durable-write helpers for ForkVault's own state directory (never the live world)."""

from __future__ import annotations

import contextlib
import os
import stat
import tempfile
from pathlib import Path

from forkvault.core.errors import PathEscapeError
from forkvault.core.relpath import RULE, normalize_rel_path


def fsync_dir(directory: Path) -> None:
    """Best-effort directory fsync (POSIX only; Windows has no directory handles for this)."""
    if os.name != "posix":
        return
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write via temp file + fsync + ``os.replace`` in the same directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".fvtmp-")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        tmp.replace(path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()
        raise
    fsync_dir(path.parent)


def make_writable(path: Path) -> None:
    path.chmod(stat.S_IMODE(path.stat().st_mode) | stat.S_IWRITE)


def make_readonly(path: Path) -> None:
    path.chmod(stat.S_IMODE(path.stat().st_mode) & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


def force_unlink(path: Path) -> None:
    """Unlink a file even if it carries the read-only attribute (Windows)."""
    try:
        path.unlink()
    except PermissionError:
        make_writable(path)
        path.unlink()


def join_inside(root: Path, rel: str) -> Path:
    """Join a RelPath onto ``root``; the resolved result must stay inside ``root``.

    Resolution follows existing symlinks/junctions, so a parent directory that links outside the
    root is rejected (``builtin.path_escape``).
    """
    norm = normalize_rel_path(rel)
    base = root.resolve()
    candidate = base.joinpath(*norm.split("/"))
    if not candidate.resolve().is_relative_to(base):
        raise PathEscapeError(
            "path resolves outside the root", context={"rule_id": RULE, "path": norm}
        )
    return candidate
