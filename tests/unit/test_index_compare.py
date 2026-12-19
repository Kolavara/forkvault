"""Derived DAG index (I-11), cross-branch compare, and the approval queue (§20)."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from forkvault.core.approval import ApprovalRequest
from forkvault.core.approval_queue import ApprovalQueue, QueueBroker
from forkvault.core.clock import SteppingClock
from forkvault.core.compare import merge_base
from forkvault.core.errors import ApprovalNotFoundError, IntegrityError
from forkvault.core.hashing import TAG_BLOB, TAG_DELTASET, TAG_NODE, digest
from forkvault.core.models import ActionDigest, DeltaSet, Node, StepRecord, Usage
from forkvault.core.vault import Vault
from forkvault.shield.scanner import _canon_text
from fvtest import FIXTURE_SECRET


def _edit(vault: Vault, branch: str, text: str) -> str:
    step = vault.tool(branch)(lambda ctx, t: ctx.write_text("src/app.py", t))(text)
    assert step.node_id is not None
    return step.node_id


def _history(vault: Vault) -> tuple[str, str, str]:
    """main: root → a → b; rollback main to a (b is orphaned); side forks from a → c."""
    a = _edit(vault, "main", "print('a')\n")
    b = _edit(vault, "main", "print('b')\n")
    vault.rollback("main", a)
    vault.fork("side", "main")
    c = _edit(vault, "side", "print('c')\n")
    return a, b, c


# ---------------------------------------------------------------------- index
def test_index_is_derived_and_rebuilds_deterministically(vault: Vault) -> None:
    a, b, c = _history(vault)
    index = vault.index
    assert index.sync() == 4  # root, a, b (orphan, via its sidecar), c
    assert index.sync() == 0
    incremental = index.dump()
    index.path.unlink()  # I-11: deleting the index loses nothing
    assert index.rebuild() == 4
    assert index.dump() == incremental
    assert index.rebuild() == 4
    assert index.dump() == incremental
    dag = vault.dag()
    assert {n.node_id for n in dag.nodes} >= {a, b, c}
    assert [n.seq for n in dag.nodes] == sorted(n.seq for n in dag.nodes)
    assert {e.child for e in dag.edges} == {a, b, c}
    assert {br.name: br.head for br in dag.branches} == {"main": a, "side": c}


def test_index_counts_alerts_and_lineage_spend(vault: Vault) -> None:
    a = _edit(vault, "main", "print('a')\n")
    leak = vault.tool("main")(lambda ctx, t: None)(FIXTURE_SECRET)
    assert leak.status == "denied"
    summary = vault.index.summary(a)
    assert (summary.fs_changes, summary.db_changes, summary.intents_added) == (1, 0, 0)
    assert summary.cumulative_usd == "0"
    assert summary.created_at is not None
    assert summary.created_at.startswith("2026-01-01T")
    assert summary.branch_at_creation == "main"
    assert summary.alerts.secrets == 0  # the denied step made no node
    branch = {b.name: b for b in vault.dag().branches}["main"]
    assert branch.alerts.secrets >= 1
    assert branch.alerts.warn >= 1


def test_index_finds_cas_only_nodes_by_rebuilding(vault: Vault) -> None:
    head_id = vault.branch("main").head
    head = vault.node(head_id)
    store = vault.services.store
    step = StepRecord(
        seq=1,
        action=ActionDigest(kind="tool.call", target="x", args_hash=digest(TAG_BLOB, b"{}")),
        decisions=(),
        fs_deltas=store.put_model(TAG_DELTASET, DeltaSet(surface="fs")),
        db_deltas=store.put_model(TAG_DELTASET, DeltaSet(surface="db")),
        intents_added=(),
        outcome="ok",
        usage=Usage(usd="0.5"),
    )
    orphan = Node(kind="step", parents=(head_id,), state=head.state, step=step)
    orphan_id = store.put_model(TAG_NODE, orphan)  # no sidecar, no ref: only the CAS knows it
    vault.index.sync()
    summary = vault.index.summary(orphan_id)
    assert summary.cumulative_usd == "0.5"
    assert summary.created_at is None


def test_index_rejects_corrupt_sources(vault: Vault) -> None:
    a = _edit(vault, "main", "print('a')\n")
    runs = vault.services.layout.runs
    bad = runs / "run_corrupt" / "events.jsonl"
    bad.parent.mkdir(parents=True)
    bad.write_bytes(b'{"severity": "warn"}\n{"partial": ')  # second line incomplete: waits
    with pytest.raises(IntegrityError):
        vault.index.sync()
    bad.unlink()
    meta = vault.services.layout.meta / (a.removeprefix("sha256:") + ".json")
    meta.write_text("{}", encoding="utf-8")
    vault.index.path.unlink()
    with pytest.raises(IntegrityError):
        vault.index.sync()


# ---------------------------------------------------------------------- compare
def test_compare_reports_both_sides_and_merge_base(vault: Vault) -> None:
    a, b, c = _history(vault)
    assert merge_base(vault.services, b, c) == a
    result = vault.compare(b, c)
    assert result.merge_base == a
    assert [d.path for d in result.files] == ["src/app.py"]
    assert result.db == ()
    assert not result.empty
    same = vault.compare("side", c)
    assert same.empty
    assert same.merge_base == c


# ---------------------------------------------------------------------- approval queue
def _request(n: int = 1) -> ApprovalRequest:
    return ApprovalRequest(f"apr_{n:020d}", "proc", "python x.py", "rule", "why", "main", n)


def test_queue_broker_round_trip_and_cleanup(tmp_path: Path) -> None:
    clock = SteppingClock(datetime(2026, 1, 1, tzinfo=UTC))
    queue = ApprovalQueue(tmp_path / "approvals", clock)
    assert queue.pending() == []
    broker = QueueBroker(queue, timeout_seconds=30, poll_seconds=0.01)
    answers: list[object] = []
    thread = threading.Thread(target=lambda: answers.append(broker.request(_request())))
    thread.start()
    pending = _wait_pending(queue)
    assert pending.subject == "python x.py"
    queue.resolve(pending.approval_id, approved=True, by="tester", reason="ok")
    thread.join(10)
    assert answers
    assert answers[0].approved is True
    assert list((tmp_path / "approvals").iterdir()) == []  # both files withdrawn
    with pytest.raises(ApprovalNotFoundError):
        queue.resolve(pending.approval_id, approved=True, by="x", reason="late")


def _wait_pending(queue: ApprovalQueue) -> object:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if found := queue.pending():
            return found[0]
        time.sleep(0.01)
    raise AssertionError("no pending approval")


def test_queue_timeout_stale_answers_and_bad_input(tmp_path: Path) -> None:
    queue = ApprovalQueue(tmp_path, SteppingClock(datetime(2026, 1, 1, tzinfo=UTC)))
    timed_out = QueueBroker(queue, timeout_seconds=0.05, poll_seconds=0.01).request(_request())
    assert (timed_out.approved, timed_out.reason) == (False, "approval timed out")
    stale = tmp_path / "apr_00000000000000000002.resolution.json"
    stale.write_text('{"approved": true, "by": "old", "reason": "stale"}', encoding="utf-8")
    queue.submit(_request(2))
    assert not stale.exists()  # a stale answer is never reused
    assert [p.approval_id for p in queue.pending()] == ["apr_00000000000000000002"]
    stale.write_text("{broken", encoding="utf-8")
    assert queue.pending() == []  # answered (even if corrupt) ⇒ not pending
    with pytest.raises(IntegrityError):
        queue.wait("apr_00000000000000000002", 0, 0.01)
    with pytest.raises(ApprovalNotFoundError):
        queue.resolve("../escape", approved=True, by="x", reason="y")


# ---------------------------------------------------------------------- scanner regression
def test_tool_arg_bytes_are_scanned_as_text_not_base64() -> None:
    text = _canon_text({"body": b'{"branch": "alpha", "items": [1, 2, 3]}', "n": (b"x",)})
    assert '"branch' in text
    assert "$b" not in text
