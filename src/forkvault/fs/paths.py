"""Filesystem-aware path safety (ARCHITECTURE §6.1): joins, symlink targets, case collisions."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path, PurePosixPath

from forkvault.core.errors import PathEscapeError
from forkvault.core.fsutil import join_inside
from forkvault.core.relpath import RULE


def safe_join(root: Path, rel: str) -> Path:
    """See :func:`forkvault.core.fsutil.join_inside`."""
    return join_inside(root, rel)


def symlink_target_inside(link_rel: str, target: str) -> str:
    """Validate a symlink target lexically; return it in POSIX form.

    Absolute targets and targets that climb above the root are rejected.
    """
    posix = target.replace("\\", "/")
    if posix.startswith("/") or (len(posix) > 1 and posix[1] == ":"):
        raise PathEscapeError(
            "symlink target is absolute", context={"rule_id": RULE, "path": link_rel}
        )
    parts = list(PurePosixPath(link_rel).parent.parts)
    for seg in posix.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            if not parts:
                raise PathEscapeError(
                    "symlink target escapes the root", context={"rule_id": RULE, "path": link_rel}
                )
            parts.pop()
        else:
            parts.append(seg)
    return posix


def check_case_collisions(paths: Iterable[str]) -> None:
    """Reject paths that differ only by case (portable across case-insensitive volumes)."""
    seen: dict[str, str] = {}
    for path in paths:
        folded = path.casefold()
        other = seen.get(folded)
        if other is not None and other != path:
            raise PathEscapeError(
                "paths collide on case-insensitive volumes",
                code="FV-FS-002",
                context={"rule_id": "builtin.case_collision", "path": path, "other": other},
            )
        seen[folded] = path
