"""argv validation and path scanning for subprocesses (ARCHITECTURE §0.3, §9).

Defense in depth, not containment: an argv element that names the live project root (outside
the branch workspace), or a ``..`` path that resolves outside the workspace, is denied.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from forkvault.core.errors import PolicyDeniedError

_SPLIT: Final = re.compile(r"[\\/=]")


def validate_argv(argv: Sequence[object]) -> list[str]:
    if not argv or not all(isinstance(a, str) for a in argv):
        raise PolicyDeniedError(
            "argv must be a non-empty list of strings", context={"rule_id": "builtin.argv"}
        )
    args = [str(a) for a in argv]
    if any("\x00" in a for a in args):
        raise PolicyDeniedError("argv contains a NUL byte", context={"rule_id": "builtin.argv"})
    return args


def _norm(text: str) -> str:
    text = text.replace("\\", "/").rstrip("/")
    return text.casefold() if os.name == "nt" else text


def _escapes(arg: str, workspace: Path) -> bool:
    if ".." not in _SPLIT.split(arg):
        return False
    candidate = arg.partition("=")[2] if "=" in arg and not arg.startswith(("/", ".")) else arg
    resolved = (workspace / candidate).resolve()
    return not resolved.is_relative_to(workspace.resolve())


def check_paths(args: Sequence[str], *, live_root: Path, workspace: Path) -> None:
    root, ws = _norm(str(live_root.resolve())), _norm(str(workspace.resolve()))
    for index, arg in enumerate(args[1:], start=1):
        text = _norm(arg)
        if root in text and ws not in text:
            raise PolicyDeniedError(
                "argv references the live project root outside the branch workspace",
                context={"rule_id": "builtin.argv_live_path", "index": index},
            )
        if _escapes(arg, workspace):
            raise PolicyDeniedError(
                "argv path escapes the branch workspace",
                context={"rule_id": "builtin.argv_path_escape", "index": index},
            )
