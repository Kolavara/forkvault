"""Golden hash vectors for every tag (I-03). These MUST NOT change without a tag version bump.

If one of these fails, a hashed format changed: either revert the change, or bump the affected
tag (``fv.<name>.v2``), update ARCHITECTURE §3, and regenerate the vectors deliberately.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from forkvault.core.hashing import (
    TAG_ACTION,
    TAG_BLOB,
    TAG_DB,
    TAG_DBMANIFEST,
    TAG_DBTABLE,
    TAG_DECISION,
    TAG_DELTASET,
    TAG_EVENT,
    TAG_INTENT,
    TAG_INTENTLOG,
    TAG_NODE,
    TAG_POLICY,
    TAG_RUN,
    TAG_STATE,
    TAG_TREE,
    TAGS,
    digest,
    hash_obj,
)
from forkvault.core.models import (
    EMPTY_DB_ROOT,
    EMPTY_INTENT_LOG,
    EMPTY_TREE,
    ActionDigest,
    DbManifest,
    DbRoot,
    DbRootEntry,
    DbSchemaObject,
    DbTable,
    DbTableRef,
    DeltaSet,
    FileDelta,
    HttpIntent,
    IntentLog,
    Node,
    PolicyDecision,
    RunRecord,
    StateDigest,
    SyntheticResponse,
    Tree,
    TreeEntry,
)
from forkvault.policy import default_policy
from forkvault.telemetry import event_id

A = "sha256:" + "a" * 64
B = "sha256:" + "b" * 64


def _vectors() -> dict[str, Callable[[], str]]:
    state = StateDigest.build(EMPTY_TREE, EMPTY_DB_ROOT, EMPTY_INTENT_LOG)
    return {
        TAG_BLOB: lambda: digest(TAG_BLOB, b"hello forkvault\n"),
        TAG_TREE: lambda: hash_obj(
            TAG_TREE,
            Tree(
                entries=(
                    TreeEntry(name="café.txt", kind="file", mode=0o644, oid=A),
                    TreeEntry(name="src", kind="tree", mode=None, oid=B),
                )
            ),
        ),
        TAG_DBTABLE: lambda: hash_obj(
            TAG_DBTABLE,
            DbTable(
                name="users",
                sql="CREATE TABLE users(id INTEGER PRIMARY KEY, s REAL, b BLOB)",
                columns=("id", "s", "b"),
                pk=("id",),
                rows=((1, {"$f": "0.1"}, {"$blob": A}), (2, None, None)),
            ),
        ),
        TAG_DB: lambda: hash_obj(
            TAG_DB,
            DbManifest(
                tables=(DbTableRef(name="users", oid=A),),
                schema_objects=(
                    DbSchemaObject(
                        type="index", name="i", tbl_name="users", sql="CREATE INDEX i ON users(s)"
                    ),
                ),
            ),
        ),
        TAG_DBMANIFEST: lambda: hash_obj(
            TAG_DBMANIFEST, DbRoot(dbs=(DbRootEntry(alias="app", digest=A),))
        ),
        TAG_INTENT: lambda: hash_obj(
            TAG_INTENT,
            HttpIntent(
                seq=1,
                step_seq=3,
                method="POST",
                url="https://api.example.com/v1/x",
                headers=(("content-type", "application/json"),),
                body=A,
                media_type="application/json",
                idempotency_key="fv-0123456789ab",
                decision=B,
                synthetic=SyntheticResponse(status=202, headers=(), body=None),
            ),
        ),
        TAG_INTENTLOG: lambda: hash_obj(TAG_INTENTLOG, IntentLog(intents=(A, B))),
        TAG_DELTASET: lambda: hash_obj(
            TAG_DELTASET,
            DeltaSet(
                surface="fs",
                fs=(
                    FileDelta(
                        path="src/a.py",
                        op="modify",
                        kind="file",
                        before=A,
                        after=B,
                        before_mode=0o644,
                        after_mode=0o755,
                        size_after=12,
                        binary=False,
                    ),
                ),
            ),
        ),
        TAG_DECISION: lambda: hash_obj(
            TAG_DECISION,
            PolicyDecision(
                surface="fs",
                action=A,
                effect="deny",
                rule_id="filesystem.deny_write[0]",
                reason="write to a denied path",
                policy_digest=B,
            ),
        ),
        TAG_ACTION: lambda: ActionDigest(kind="tool.call", target="edit", args_hash=A).action_id,
        TAG_STATE: lambda: state.root,
        TAG_NODE: lambda: Node(kind="root", parents=(), state=state, step=None).node_id,
        TAG_RUN: lambda: hash_obj(
            TAG_RUN, RunRecord(policy_digest=A, baseline=B, agent_kind="scripted")
        ),
        TAG_EVENT: lambda: event_id("run_0123456789abcdef0123", 42),
        TAG_POLICY: lambda: default_policy().digest,
    }


GOLDEN: dict[str, str] = {
    "fv.action.v1": "sha256:0ec50969d67ec560ba2e89c2e8f70df1b0aa623193d09cd787aeea24c9d599b6",
    "fv.blob.v1": "sha256:b329ec8e4c3adfa36cc718392f1c482212650525ee3efed75f194b600c2d8395",
    "fv.db.v1": "sha256:0d54a86c298e9d581af38ad966d87105ecd959de47f54bcba1b654f927df381f",
    "fv.dbmanifest.v1": "sha256:83bddd1d7daf0b6ba04015476cd8180f4e36b99ca4aeff0731092a7924437117",
    "fv.dbtable.v1": "sha256:d794b6b6d7182d22088006411453e93e20195900afc7f501ca6cfe98a51bae47",
    "fv.decision.v1": "sha256:1d84c129728d7d209fa7abed5cf9180c89b933680f5d75ae6cac3a3bbfd1d6f8",
    "fv.deltaset.v1": "sha256:79200490387e014b92f1036134fa06dc746b23c66b9b11156c9f2354324ea924",
    "fv.event.v1": "evt_d07b130d75e3fb5b40c5",
    "fv.intent.v1": "sha256:260a28dd517a5a10a7dd48208ec8cfff0a0ea2c75b00496f52da9c3358b2693b",
    "fv.intentlog.v1": "sha256:fd2c2a8a7ed3da11f45b55decd391a0f7ed1da8e499ddd47d8b96f88209267b4",
    "fv.node.v1": "sha256:002274f9b13e1cc3586e739ee2d1009a5d564233134c3c1f91afbe56fbb723ad",
    "fv.policy.v1": "sha256:8f9750d4e91b7ec6a543636930ced7e245320034f238bd5fa068403b9bf53451",
    "fv.run.v1": "sha256:8097b962f309fbacc7653485d61a432431b1123c30f8e6f2bcf7b312e2a79b36",
    "fv.state.v1": "sha256:07c31a2fe29e632bb4e3954030c72c11f7784b7e82aa6af1ce8cfe38a53f49cc",
    "fv.tree.v1": "sha256:604dffd24ba690593a32a9fb420dca61959f3d9502071247390373d01bf6fd3e",
}

EMPTY = {
    "tree": "sha256:0ee598f38c5e48ccf5c96f55ae08cc4e5c5a785e96646fd9d811c382a71d9df7",
    "db_root": "sha256:f62241fc69a13798cbc7fb9bb854f005624f248fdd9a81a22c832c30c7cf28e5",
    "intent_log": "sha256:4a27d753b323117378daa4824beb54723d8cae4550b743a7ccaf654b4ff81754",
}


def test_every_tag_has_a_vector() -> None:
    assert set(_vectors()) == set(TAGS)


@pytest.mark.parametrize("tag", sorted(TAGS))
def test_golden_vector(tag: str) -> None:
    assert _vectors()[tag]() == GOLDEN[tag]


def test_empty_surface_digests() -> None:
    assert {"tree": EMPTY_TREE, "db_root": EMPTY_DB_ROOT, "intent_log": EMPTY_INTENT_LOG} == EMPTY
