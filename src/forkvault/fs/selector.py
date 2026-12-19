"""Build the FS surface's path selector from policy (ARCHITECTURE §5, §9)."""

from __future__ import annotations

from pathlib import Path

from forkvault.policy.matchers import GlobList, PathSelector
from forkvault.policy.schema import Policy

_DB_SIDECARS = ("", "-journal", "-wal", "-shm")


def build_selector(policy: Policy, root: Path, state_dir: Path) -> PathSelector:
    """Tracked = include minus exclude, the state dir, and declared DB files (owned by db/)."""
    exact = {(db.path + suffix).casefold() for db in policy.databases for suffix in _DB_SIDECARS}
    prefixes: list[str] = []
    resolved_root = root.resolve()
    resolved_state = state_dir.resolve()
    if resolved_state.is_relative_to(resolved_root) and resolved_state != resolved_root:
        prefixes.append(resolved_state.relative_to(resolved_root).as_posix().casefold() + "/")
    return PathSelector(
        include=GlobList(policy.project.include),
        exclude=GlobList(policy.project.exclude),
        always_excluded=frozenset(exact),
        excluded_prefixes=tuple(prefixes),
    )
