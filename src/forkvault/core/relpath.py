"""Pure, OS-independent ``RelPath`` normalization (ARCHITECTURE §6.1).

Filesystem-aware checks (symlinks, case collisions) live in ``forkvault.fs.paths``; this module is
pure string logic so that ``core`` models can validate paths without importing a surface package.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Final

from forkvault.core.errors import PathEscapeError

MAX_SEGMENT_BYTES: Final = 255
MAX_PATH_CHARS: Final = 4096
_DRIVE: Final = re.compile(r"^[A-Za-z]:")
_INVALID: Final = frozenset('<>"|?*')
_RESERVED: Final = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
    | {"CONIN$", "CONOUT$"}
)
RULE: Final = "builtin.path_escape"


def _reject(reason: str, raw: str) -> PathEscapeError:
    return PathEscapeError(f"path rejected: {reason}", context={"rule_id": RULE, "path": raw})


def _check_segment(seg: str, raw: str) -> None:
    if ":" in seg:
        raise _reject("NTFS alternate data stream or drive separator", raw)
    if any(ord(ch) < 32 or ch in _INVALID for ch in seg):
        raise _reject("control or reserved character", raw)
    if seg.endswith((".", " ")):
        raise _reject("trailing dot or space", raw)
    if seg.split(".", maxsplit=1)[0].rstrip(" ").upper() in _RESERVED:
        raise _reject("Windows reserved device name", raw)
    if len(seg.encode("utf-8")) > MAX_SEGMENT_BYTES:
        raise _reject("segment too long", raw)


def normalize_rel_path(raw: str) -> str:
    """Return the normalized POSIX relative path or raise :class:`PathEscapeError`."""
    text = unicodedata.normalize("NFC", raw).replace("\\", "/")
    if text.startswith("/"):
        raise _reject("absolute, UNC, or device path", raw)
    if _DRIVE.match(text):
        raise _reject("drive-qualified path", raw)
    parts: list[str] = []
    for seg in text.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            raise _reject("parent traversal", raw)
        _check_segment(seg, raw)
        parts.append(seg)
    if not parts:
        raise _reject("empty path", raw)
    out = "/".join(parts)
    if len(out) > MAX_PATH_CHARS:
        raise _reject("path too long", raw)
    return out


def relpath_validator(value: str) -> str:
    """Pydantic ``AfterValidator`` adapter: ForkVault errors become ``ValueError``."""
    try:
        return normalize_rel_path(value)
    except PathEscapeError as exc:
        raise ValueError(exc.message) from exc
