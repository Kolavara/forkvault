"""Matchers: gitignore-style path globs, normalized argv, host patterns (ARCHITECTURE §9)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PureWindowsPath
from typing import Final

import pathspec

_EXEC_SUFFIXES: Final = (".exe", ".com", ".bat", ".cmd", ".ps1")


class GlobList:
    """Ordered gitignore-style globs; reports the index of the first match (for ``rule_id``).

    ``casefold=True`` matches case-insensitively on every OS. ForkVault uses it for deny-type
    lists so a deny cannot be sidestepped by case on case-insensitive volumes, while keeping
    decisions identical across operating systems (I-03).
    """

    def __init__(self, patterns: Sequence[str], *, casefold: bool = False) -> None:
        self.patterns = tuple(patterns)
        self.casefold = casefold
        self._specs = tuple(
            pathspec.PathSpec.from_lines("gitignore", [p.casefold() if casefold else p])
            for p in self.patterns
        )

    def first_match(self, rel_path: str) -> int | None:
        candidate = rel_path.casefold() if self.casefold else rel_path
        for index, spec in enumerate(self._specs):
            if spec.match_file(candidate):
                return index
        return None

    def matches(self, rel_path: str) -> bool:
        return self.first_match(rel_path) is not None


@dataclass(frozen=True)
class PathSelector:
    """Which project paths are tracked by the FS surface."""

    include: GlobList
    exclude: GlobList
    always_excluded: frozenset[str]  # casefolded exact paths (state dir, DB files)
    excluded_prefixes: tuple[str, ...]  # casefolded "dir/" prefixes

    def selects(self, rel_path: str) -> bool:
        folded = rel_path.casefold()
        if folded in self.always_excluded or folded.startswith(self.excluded_prefixes):
            return False
        return self.include.matches(rel_path) and not self.exclude.matches(rel_path)

    def prunes_dir(self, rel_dir: str) -> bool:
        folded = rel_dir.casefold() + "/"
        if folded.startswith(self.excluded_prefixes):
            return True
        return self.exclude.matches(rel_dir + "/")


def normalize_argv(argv: Sequence[str]) -> str:
    """argv[0] → basename without executable extension; args joined by single spaces."""
    if not argv:
        return ""
    head = PureWindowsPath(argv[0]).name  # splits on both "/" and "\\"
    lowered = head.lower()
    for suffix in _EXEC_SUFFIXES:
        if lowered.endswith(suffix):
            head = head[: -len(suffix)]
            break
    return " ".join([head, *argv[1:]])


_SHELLS: Final = {
    "sh": ("-c",),
    "bash": ("-c",),
    "zsh": ("-c",),
    "dash": ("-c",),
    "fish": ("-c",),
    "cmd": ("/c", "/k"),
    "powershell": ("-command", "-c", "-encodedcommand", "-e"),
    "pwsh": ("-command", "-c", "-encodedcommand", "-e"),
}


def is_shell_invocation(argv: Sequence[str]) -> bool:
    """True for ``sh -c``, ``cmd /c``, ``powershell -Command`` and friends."""
    if not argv:
        return False
    head = normalize_argv(argv[:1]).lower()
    flags = _SHELLS.get(head)
    if flags is None:
        return False
    return any(arg.lower() in flags for arg in argv[1:])


def host_matches(pattern: str, host: str) -> bool:
    """Exact match, or a leading ``*.`` wildcard that does not match the apex."""
    pattern = pattern.lower().rstrip(".")
    host = host.lower().rstrip(".")
    if pattern.startswith("*."):
        suffix = pattern[1:]
        return host.endswith(suffix) and host != suffix[1:]
    return host == pattern


def first_regex(patterns: Sequence[str], text: str) -> int | None:
    for index, pattern in enumerate(patterns):
        if re.search(pattern, text):
            return index
    return None
