"""File deltas between two states, and on-demand unified diffs (never stored)."""

from __future__ import annotations

import difflib
from typing import Final, Literal

from forkvault.core.cas import ObjectStore
from forkvault.core.models import FileDelta
from forkvault.fs.tree import FileEntry, FlatTree

BINARY_SNIFF_BYTES: Final = 8192


def is_binary(data: bytes) -> bool:
    if b"\x00" in data[:BINARY_SNIFF_BYTES]:
        return True
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


def _delta(
    store: ObjectStore, path: str, a: FileEntry | None, b: FileEntry | None, ref: FileEntry
) -> FileDelta:
    op: Literal["add", "modify", "delete", "mode"]
    if a is None:
        op = "add"
    elif b is None:
        op = "delete"
    elif a.kind != b.kind or a.oid != b.oid:
        op = "modify"
    else:
        op = "mode"
    data = store.get_blob(ref.oid) if ref.kind == "file" else b""
    return FileDelta(
        path=path,
        op=op,
        kind=ref.kind,
        before=a.oid if a else None,
        after=b.oid if b else None,
        before_mode=a.mode if a else None,
        after_mode=b.mode if b else None,
        size_after=len(data) if b is not None else None,
        binary=is_binary(data),
    )


def diff_flat(store: ObjectStore, a: FlatTree, b: FlatTree) -> tuple[FileDelta, ...]:
    """Deltas sorted by path. Rename = delete + add."""
    return tuple(
        _delta(store, path, a.get(path), b.get(path), b.get(path) or a[path])
        for path in sorted(set(a) | set(b))
        if a.get(path) != b.get(path)
    )


def unified_diff(store: ObjectStore, delta: FileDelta, context: int = 3) -> str:
    if delta.binary:
        return f"Binary files a/{delta.path} and b/{delta.path} differ\n"
    before = store.get_blob(delta.before).decode("utf-8") if delta.before else ""
    after = store.get_blob(delta.after).decode("utf-8") if delta.after else ""
    lines = difflib.unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile=f"a/{delta.path}" if delta.before else "/dev/null",
        tofile=f"b/{delta.path}" if delta.after else "/dev/null",
        n=context,
    )
    return "".join(lines)
