"""Refs CAS/locks (I-07/I-08), journal state machine (§8), telemetry contract (§12), ids/clock."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from forkvault.core.clock import FrozenClock, SteppingClock, SystemClock, format_ts
from forkvault.core.errors import (
    BranchExistsError,
    BranchNotFoundError,
    CommitFailedError,
    ForkVaultError,
    GenerationMismatchError,
    IntegrityError,
    LockHeldError,
)
from forkvault.core.ids import (
    SeededIdProvider,
    SystemIdProvider,
    new_commit_id,
    new_run_id,
    seeded_rng,
)
from forkvault.core.journal import CommitJournal, JournalStore
from forkvault.core.layout import Layout
from forkvault.core.models import Branch
from forkvault.core.refs import RefStore
from forkvault.telemetry import EventBus, EventEnvelope, JsonlSink, MemorySink, event_id

H = "sha256:" + "b" * 64


def refs(tmp_path: Path) -> RefStore:
    layout = Layout(tmp_path, tmp_path / ".forkvault")
    layout.ensure()
    return RefStore(layout)


def test_branch_cas_and_errors(tmp_path: Path) -> None:
    store = refs(tmp_path)
    branch = Branch(name="main", head=H, fork_point=H, baseline=H)
    store.create_branch(branch)
    with pytest.raises(BranchExistsError):
        store.create_branch(branch)
    updated = store.update_branch(branch, 0)
    assert updated.generation == 1
    assert store.read_branch("main").generation == 1
    with pytest.raises(GenerationMismatchError):
        store.update_branch(branch, 0)  # stale generation
    with pytest.raises(BranchNotFoundError):
        store.read_branch("nope")
    assert [b.name for b in store.list_branches()] == ["main"]
    (tmp_path / ".forkvault" / "refs" / "branches" / "main.json").write_text(
        "{bad", encoding="utf-8"
    )
    with pytest.raises(IntegrityError):
        store.read_branch("main")


def test_lock_is_exclusive_and_released(tmp_path: Path) -> None:
    store = refs(tmp_path)
    with store.lock("main"), pytest.raises(LockHeldError), store.lock("main"):
        pass
    with store.lock("main"):
        pass


def test_baseline_ref(tmp_path: Path) -> None:
    store = refs(tmp_path)
    with pytest.raises(BranchNotFoundError):
        store.read_baseline()
    store.write_baseline(H)
    assert store.read_baseline() == H


def test_journal_state_machine(tmp_path: Path) -> None:
    store = JournalStore(tmp_path / "journal")
    journal = store.begin(CommitJournal(commit_id="c1", branch="main", base=H, head=H))
    assert [j.commit_id for j in store.pending()] == ["c1"]
    with pytest.raises(CommitFailedError):
        store.transition(journal, "DONE")  # must pass through FINALIZING
    journal = store.transition(journal, "FINALIZING")
    journal = store.transition(journal, "DONE")
    assert store.read("c1").state == "DONE"
    assert store.pending() == []
    with pytest.raises(CommitFailedError):
        store.transition(journal, "ABORTED")
    with pytest.raises(CommitFailedError):
        store.begin(CommitJournal(commit_id="c2", branch="main", base=H, head=H, state="DONE"))
    with pytest.raises(IntegrityError):
        store.read("missing")
    assert JournalStore(tmp_path / "nothing").all() == []


def test_event_bus_contract(tmp_path: Path) -> None:
    memory = MemorySink()
    jsonl = JsonlSink(tmp_path / "events.jsonl")
    clock = SteppingClock(datetime(2026, 12, 19, 13, 12, tzinfo=UTC))
    bus = EventBus("run_x", clock, [memory])
    bus.add_sink(jsonl)
    first = bus.emit("branch.forked", {"from_node": H, "new_branch": "b"}, branch="b")
    second = bus.emit("step.started", {"action": {"kind": "tool.call", "target": "t"}}, step_seq=1)
    assert (first.seq, second.seq) == (1, 2)
    assert bus.last_seq == 2
    assert first.event_id == event_id("run_x", 1)
    assert first.event_id.startswith("evt_")
    assert first.ts == "2026-12-19T13:12:00.000Z"
    assert second.ts == "2026-12-19T13:12:00.001Z"
    lines = (tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()
    parsed = [EventEnvelope.model_validate_json(line) for line in lines]
    assert parsed == memory.events
    assert json.loads(lines[0])["schema"] == "forkvault.event/v1"
    with pytest.raises(ForkVaultError):
        bus.emit("not.a.type", {})
    with pytest.raises(ForkVaultError):
        bus.emit("branch.forked", {"from_node": H})  # missing field
    assert bus.last_seq == 2  # failed emits never consume a seq (gap-free)


def test_ids_and_clocks() -> None:
    a, b = SeededIdProvider("s"), SeededIdProvider("s")
    assert [a.new_hex(10) for _ in range(3)] == [b.new_hex(10) for _ in range(3)]
    assert len(SeededIdProvider("s").new_hex(40)) == 80
    assert new_run_id(a).startswith("run_")
    assert len(new_commit_id(a)) == 24
    assert len(SystemIdProvider().new_hex(4)) == 8
    assert seeded_rng(1).random() == seeded_rng(1).random()
    moment = datetime(2026, 1, 1, tzinfo=UTC)
    assert FrozenClock(moment).now() == moment
    stepping = SteppingClock(moment, timedelta(seconds=1))
    assert stepping.now() < stepping.now()
    assert SystemClock().now().tzinfo is not None
    assert format_ts(moment) == "2026-01-01T00:00:00.000Z"
