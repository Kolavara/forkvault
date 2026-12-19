"""CAS (I-01) and model invariants (§4)."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest
from pydantic import ValidationError

from forkvault.core.cas import ObjectStore
from forkvault.core.errors import IntegrityError, ObjectMissingError
from forkvault.core.hashing import TAG_BLOB, TAG_NODE, TAG_TREE, canonical_bytes, digest
from forkvault.core.models import (
    EMPTY_DB_ROOT,
    EMPTY_INTENT_LOG,
    EMPTY_TREE,
    ActionDigest,
    Branch,
    Node,
    StateDigest,
    StepRecord,
    Tree,
    TreeEntry,
    Usage,
)

H = "sha256:" + "a" * 64


def test_put_is_idempotent_and_readonly(tmp_path: Path) -> None:
    store = ObjectStore(tmp_path / "objects")
    oid = store.put_blob(b"hello")
    assert store.put_blob(b"hello") == oid == digest(TAG_BLOB, b"hello")
    path = store.path_of(oid)
    assert path.read_bytes() == b"hello"  # raw payload storage (hardlink-able, I-12)
    assert not path.stat().st_mode & stat.S_IWUSR
    assert store.get_blob(oid) == b"hello"
    assert list((tmp_path / "objects" / "tmp").iterdir()) == []


def test_reads_rehash_and_detect_corruption(tmp_path: Path) -> None:
    store = ObjectStore(tmp_path / "objects")
    oid = store.put_blob(b"payload")
    path = store.path_of(oid)
    path.chmod(0o644)
    path.write_bytes(b"corrupt")
    with pytest.raises(IntegrityError) as info:
        store.get_blob(oid)
    assert info.value.context["expected"] == oid
    assert info.value.context["actual"] == digest(TAG_BLOB, b"corrupt")


def test_wrong_tag_missing_and_malformed(tmp_path: Path) -> None:
    store = ObjectStore(tmp_path / "objects")
    oid = store.put_blob(b"x")
    with pytest.raises(IntegrityError):
        store.get(oid, TAG_TREE)
    with pytest.raises(ObjectMissingError):
        store.get_blob("sha256:" + "0" * 64)
    with pytest.raises(IntegrityError):
        store.path_of("sha256:short")


def test_model_roundtrip_and_schema_mismatch(tmp_path: Path) -> None:
    store = ObjectStore(tmp_path / "objects")
    tree = Tree(entries=(TreeEntry(name="a", kind="file", mode=0o644, oid=H),))
    oid = store.put_model(TAG_TREE, tree)
    assert store.get_model(oid, TAG_TREE, Tree) == tree
    blob_as_tree = store.put(TAG_TREE, b'{"not":"a tree"}')
    with pytest.raises(IntegrityError):
        store.get_model(blob_as_tree, TAG_TREE, Tree)
    assert store.find_prefix(oid[7:15]) == [oid]
    assert store.find_prefix("ab") == []


def test_state_digest_root_is_validated() -> None:
    good = StateDigest.build(EMPTY_TREE, EMPTY_DB_ROOT, EMPTY_INTENT_LOG)
    with pytest.raises(ValidationError):
        StateDigest(fs_root=EMPTY_TREE, db_root=EMPTY_DB_ROOT, http_root=EMPTY_INTENT_LOG, root=H)
    assert StateDigest.model_validate(good.model_dump()) == good


def _step(seq: int = 1) -> StepRecord:
    action = ActionDigest(kind="tool.call", target="t", args_hash=H)
    return StepRecord(
        seq=seq,
        action=action,
        decisions=(),
        fs_deltas=H,
        db_deltas=H,
        intents_added=(),
        outcome="ok",
        usage=Usage(),
    )


def test_node_shape_and_identity() -> None:
    state = StateDigest.build(EMPTY_TREE, EMPTY_DB_ROOT)
    root = Node(kind="root", parents=(), state=state, step=None)
    assert root.seq == 0
    assert root.node_id.startswith("sha256:")
    assert root.node_id == Node(kind="root", parents=(), state=state, step=None).node_id
    step = Node(kind="step", parents=(root.node_id,), state=state, step=_step())
    assert step.seq == 1
    assert step.node_id != root.node_id
    with pytest.raises(ValidationError):
        Node(kind="root", parents=(H,), state=state, step=None)
    with pytest.raises(ValidationError):
        Node(kind="step", parents=(), state=state, step=_step())
    with pytest.raises(ValidationError):
        _step(0)


def test_hashed_models_are_frozen_strict_and_closed() -> None:
    state = StateDigest.build(EMPTY_TREE, EMPTY_DB_ROOT)
    node = Node(kind="root", parents=(), state=state, step=None)
    with pytest.raises(ValidationError):
        node.kind = "step"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        Node.model_validate({**node.model_dump(), "extra": 1})
    with pytest.raises(ValidationError):
        Usage(input_tokens="5")  # type: ignore[arg-type]  # strict: no coercion
    with pytest.raises(ValidationError):
        Tree(
            entries=(
                TreeEntry(name="b", kind="file", mode=0o644, oid=H),
                TreeEntry(name="a", kind="file", mode=0o644, oid=H),
            )
        )


def test_branch_name_rules() -> None:
    Branch(name="feature-1.x_y", head=H, fork_point=H, baseline=H)
    for bad in ("Main", "-x", "a b", "", "x" * 64):
        with pytest.raises(ValidationError):
            Branch(name=bad, head=H, fork_point=H, baseline=H)


def test_node_tag_used_for_node_ids() -> None:
    state = StateDigest.build(EMPTY_TREE, EMPTY_DB_ROOT)
    node = Node(kind="root", parents=(), state=state, step=None)
    assert node.node_id == digest(TAG_NODE, canonical_bytes(node))
