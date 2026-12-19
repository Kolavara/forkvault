"""FS surface internals: diffs, stat cache, materializer fallbacks, live apply edge cases."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from forkvault.core.cas import ObjectStore
from forkvault.core.errors import DriftDetectedError, FsError
from forkvault.core.models import FileDelta
from forkvault.fs import apply, materialize
from forkvault.fs.diff import diff_flat, is_binary, unified_diff
from forkvault.fs.materialize import Materializer
from forkvault.fs.scanner import StatCache, live_entry, same_content, scan_tree
from forkvault.fs.tree import FileEntry, build_tree, load_tree
from forkvault.policy.matchers import GlobList, PathSelector

SELECT_ALL = PathSelector(GlobList(["**"]), GlobList([]), frozenset(), ())


@pytest.fixture
def store(tmp_path: Path) -> ObjectStore:
    return ObjectStore(tmp_path / "objects")


def entry(store: ObjectStore, data: bytes, mode: int = 0o644) -> FileEntry:
    return FileEntry("file", mode, store.put_blob(data))  # type: ignore[arg-type]


def test_is_binary() -> None:
    assert is_binary(b"a\x00b")
    assert is_binary(b"\xff\xfe")
    assert not is_binary("héllo".encode())


def test_diff_ops_and_unified(store: ObjectStore) -> None:
    a = {
        "m.txt": entry(store, b"one\n"),
        "d.txt": entry(store, b"gone\n"),
        "x.sh": entry(store, b"run\n"),
    }
    b = {
        "m.txt": entry(store, b"two\n"),
        "n.bin": entry(store, b"\x00\x01"),
        "x.sh": entry(store, b"run\n", 0o755),
    }
    deltas = {d.path: d for d in diff_flat(store, a, b)}
    assert {p: d.op for p, d in deltas.items()} == {
        "d.txt": "delete",
        "m.txt": "modify",
        "n.bin": "add",
        "x.sh": "mode",
    }
    assert deltas["n.bin"].binary
    assert deltas["n.bin"].size_after == 2
    assert "Binary files" in unified_diff(store, deltas["n.bin"])
    patch = unified_diff(store, deltas["m.txt"])
    assert "-one" in patch
    assert "+two" in patch
    assert "/dev/null" in unified_diff(store, deltas["d.txt"])


def test_tree_roundtrip_and_hash_only(store: ObjectStore) -> None:
    flat = {"a/b/c.txt": entry(store, b"c"), "a/d.txt": entry(store, b"d"), "e": entry(store, b"e")}
    root = build_tree(flat, store)
    assert build_tree(flat, None) == root
    assert load_tree(store, root) == flat


def test_stat_cache_trusts_only_old_entries(tmp_path: Path, store: ObjectStore) -> None:
    base = tmp_path / "ws"
    base.mkdir()
    old = base / "old.txt"
    old.write_bytes(b"old")
    past = old.stat().st_mtime - 3600
    os.utime(old, (past, past))
    (base / "fresh.txt").write_bytes(b"fresh")
    cache = StatCache(tmp_path / "cache.json")
    first = scan_tree(base, SELECT_ALL, store=store, cache=cache)
    cache.save()
    reloaded = StatCache(tmp_path / "cache.json")
    assert reloaded.lookup("old.txt", old.stat()) == first["old.txt"].oid
    assert reloaded.lookup("fresh.txt", (base / "fresh.txt").stat()) is None  # racy ⇒ rehash
    assert scan_tree(base, SELECT_ALL, store=store, cache=reloaded) == first


def test_selector_prunes_excluded_dirs(tmp_path: Path) -> None:
    (tmp_path / "keep").mkdir()
    (tmp_path / "keep" / "a.txt").write_bytes(b"a")
    (tmp_path / "skip").mkdir()
    (tmp_path / "skip" / "b.txt").write_bytes(b"b")
    selector = PathSelector(GlobList(["**"]), GlobList(["skip/**"]), frozenset(), ("state/",))
    assert list(scan_tree(tmp_path, selector)) == ["keep/a.txt"]
    assert selector.prunes_dir("state")
    assert not selector.selects("state/x")


def test_live_entry_and_same_content(tmp_path: Path) -> None:
    path = tmp_path / "f.txt"
    assert live_entry(path, "f.txt") is None
    path.write_bytes(b"x")
    found = live_entry(path, "f.txt")
    assert found is not None
    assert same_content(found, found)
    assert not same_content(found, None)
    assert same_content(None, None)
    assert not same_content(found, FileEntry("symlink", None, found.oid))


def test_materializer_hardlink_fallback_and_fake_reflink(
    tmp_path: Path, store: ObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    readonly = Materializer(store, "auto", lambda rel: rel.startswith("vendor/"))

    def no_link(src: object, dst: object) -> None:
        raise OSError("cross-device")

    monkeypatch.setattr(materialize.os, "link", no_link)
    readonly.write(ws, "vendor/lib.txt", entry(store, b"lib"))
    assert (ws / "vendor" / "lib.txt").stat().st_nlink == 1  # private copy instead

    def fake_clone(src: Path, dst: Path) -> bool:
        shutil.copyfile(src, dst)
        return True

    monkeypatch.setattr(materialize, "try_reflink", fake_clone)
    Materializer(store, "reflink", lambda rel: False).write(ws, "src/a.txt", entry(store, b"a"))
    target = ws / "src" / "a.txt"
    assert target.read_bytes() == b"a"
    target.write_bytes(b"writable clone")  # the clone must not inherit the CAS read-only bit


def test_materializer_symlink_entries(tmp_path: Path, store: ObjectStore) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    link = FileEntry("symlink", None, store.put_blob(b"target.txt"))
    writer = Materializer(store, "copy", lambda rel: False)
    try:
        (tmp_path / "probe").symlink_to("x")
    except OSError:  # Windows without symlink privilege: fail closed with FV-FS-006
        with pytest.raises(FsError, match="symlink"):
            writer.write(ws, "link", link)
        return
    writer.write(ws, "link", link)
    assert (ws / "link").is_symlink()
    writer.write(ws, "link", link)  # replacing an existing link
    writer.remove(ws, "link", link)
    assert not (ws / "link").is_symlink()


def test_materializer_overwrites_existing_file(tmp_path: Path, store: ObjectStore) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    writer = Materializer(store, "copy", lambda rel: False)
    writer.write(ws, "a/f.txt", entry(store, b"one"))
    writer.write(ws, "a/f.txt", entry(store, b"two"))
    assert (ws / "a" / "f.txt").read_bytes() == b"two"
    writer.remove(ws, "missing.txt", None)  # absent paths are a no-op


def _flat(store: ObjectStore, **files: bytes) -> dict[str, FileEntry]:
    return {name.replace("__", "/"): entry(store, data) for name, data in files.items()}


def test_replace_retry_then_success_and_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(apply.time, "sleep", lambda s: None)
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.write_bytes(b"x")
    real_replace = Path.replace
    calls = {"n": 0}

    def flaky(self: Path, target: Path) -> Path:
        calls["n"] += 1
        if calls["n"] < 3:
            raise PermissionError("sharing violation")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", flaky)
    apply._replace_with_retry(src, dst)
    assert dst.read_bytes() == b"x"

    def always(self: Path, target: Path) -> Path:
        raise PermissionError("locked")

    monkeypatch.setattr(Path, "replace", always)
    src.write_bytes(b"y")
    with pytest.raises(FsError) as info:
        apply._replace_with_retry(src, dst)
    assert info.value.code == "FV-FS-008"


def test_prepare_failure_cleans_up(
    tmp_path: Path, store: ObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = apply.LiveTree(tmp_path / "live", SELECT_ALL, store)
    live.root.mkdir()
    base = {}
    head = _flat(store, a__one=b"1", b__two=b"2")
    real = apply._write_temp

    def fail_second(st: ObjectStore, e: FileEntry, tmp: Path) -> None:
        if "two" in tmp.name:
            raise OSError("disk full")
        real(st, e, tmp)

    monkeypatch.setattr(apply, "_write_temp", fail_second)
    with pytest.raises(OSError, match="disk full"):
        apply.prepare(live, "cmt_000000000000abcdef", base, head)
    assert list(live.root.rglob("*")) == []  # temps and created dirs removed


def test_recover_detects_divergence(tmp_path: Path, store: ObjectStore) -> None:
    live = apply.LiveTree(tmp_path, SELECT_ALL, store)
    base = _flat(store, f=b"base")
    head = _flat(store, f=b"head")
    (tmp_path / "f").write_bytes(b"someone else")
    with pytest.raises(DriftDetectedError):
        apply.recover(live, "cmt_000000000000abcdef", base, head, redo=True)
    (tmp_path / "f").write_bytes(b"base")
    apply.recover(live, "cmt_000000000000abcdef", base, head, redo=True)
    assert (tmp_path / "f").read_bytes() == b"head"
    apply.recover(live, "cmt_000000000000abcdef", head, {}, redo=True)  # delete path
    assert not (tmp_path / "f").exists()


def test_filedelta_requires_relpath() -> None:
    with pytest.raises(ValueError, match="parent traversal"):
        FileDelta(
            path="../x",
            op="add",
            kind="file",
            before=None,
            after=None,
            before_mode=None,
            after_mode=None,
            size_after=None,
            binary=False,
        )
