"""WebSocket telemetry stream and interactive (UI) approval resolution (§20)."""

from __future__ import annotations

import sys
import threading
from collections.abc import Iterator
from typing import Any

import pytest
from starlette.websockets import WebSocketDisconnect

from forkvault.core.lifecycle import StepResult
from forkvault.server.hub import TelemetryHub
from forkvault.telemetry.events import EventEnvelope
from fvapi import TOKEN, Api, api_for, wait_for
from fvtest import Project, new_p2_vault

PY = sys.executable
DEPLOY = [PY, "scripts/deploy.py"]


@pytest.fixture
def api(p2_project: Project) -> Iterator[Api]:
    with api_for(p2_project) as opened:
        yield opened


def _frames(ws: Any, n: int) -> list[dict[str, Any]]:
    return [ws.receive_json() for _ in range(n)]


# ---------------------------------------------------------------------- telemetry stream
def test_ws_sends_history_then_live_events_without_gaps(api: Api) -> None:
    history = api.hub.recent(run_id=api.vault.run_id)
    assert [e.seq for e in history] == list(range(1, len(history) + 1))
    url = f"/ws/telemetry?token={TOKEN}&run_id={api.vault.run_id}"
    with api.client.websocket_connect(url) as ws:
        backlog = _frames(ws, len(history))
        assert [f["seq"] for f in backlog] == [e.seq for e in history]
        assert backlog[0]["schema"] == "forkvault.event/v1"
        assert backlog[0]["type"] == "run.started"
        wait_for(lambda: api.hub.subscribers == 1)
        api.client.post("/api/branches/fork", json={"name": "live"})
        live = ws.receive_json()
        assert live["type"] == "branch.forked"
        assert live["seq"] == backlog[-1]["seq"] + 1
        assert live["data"] == {"from_node": api.vault.branch("main").head, "new_branch": "live"}
        EventEnvelope.model_validate(live)
    wait_for(lambda: api.hub.subscribers == 0)


def test_ws_backfill_after_seq(api: Api) -> None:
    api.vault.fork("one")
    api.vault.fork("two")
    last = api.hub.recent(run_id=api.vault.run_id)[-1].seq
    url = f"/ws/telemetry?token={TOKEN}&run_id={api.vault.run_id}&after_seq={last - 1}"
    with api.client.websocket_connect(url) as ws:
        frame = ws.receive_json()
        assert (frame["seq"], frame["data"]["new_branch"]) == (last, "two")


@pytest.mark.parametrize(
    ("query", "headers", "code"),
    [
        ("token=wrong", {}, 4401),
        ("", {}, 4401),
        (f"token={TOKEN}", {"Origin": "https://evil.example"}, 4403),
    ],
)
def test_ws_rejects_bad_token_and_origin(
    api: Api, query: str, headers: dict[str, str], code: int
) -> None:
    url = f"/ws/telemetry?{query}"
    with (
        pytest.raises(WebSocketDisconnect) as info,
        api.client.websocket_connect(url, headers=headers),
    ):
        pass
    assert info.value.code == code


def test_hub_tails_other_runs_and_skips_its_own(p2_project: Project) -> None:
    with new_p2_vault(p2_project) as agent:
        agent.fork("from-agent")
        runs = agent.services.layout.runs
        hub = TelemetryHub(runs, own_run_id="run_server")
        assert hub.poll() == agent.services.bus.last_seq
        assert hub.poll() == 0  # offsets advance; nothing new
        agent.fork("again")
        assert hub.poll() == 1
        assert hub.recent(run_id=agent.run_id)[-1].data["new_branch"] == "again"
        own = TelemetryHub(runs, own_run_id=agent.run_id)
        assert own.poll() == 0
        assert TelemetryHub().poll() == 0


def test_hub_background_tailer_and_corrupt_lines(p2_project: Project) -> None:
    with new_p2_vault(p2_project) as agent:
        for name in ("a", "b", "c"):
            agent.fork(name)
        assert agent.services.bus.last_seq > 3
        runs = agent.services.layout.runs
        hub = TelemetryHub(runs, own_run_id="run_server", history=3)
        hub.start(0.01)
        hub.start(0.01)  # idempotent
        wait_for(lambda: len(hub.recent()) == 3)  # history is bounded
        (runs / "run_bad").mkdir()
        (runs / "run_bad" / "events.jsonl").write_text("{not json}\n", encoding="utf-8")
        wait_for(lambda: hub.failure is not None)
        assert hub.failure is not None
        assert hub.failure.code == "FV-INT-001"
        hub.stop()


# ---------------------------------------------------------------------- UI approvals
def _run_in_thread(api: Api) -> tuple[threading.Thread, dict[str, StepResult[Any]]]:
    out: dict[str, StepResult[Any]] = {}
    thread = threading.Thread(target=lambda: out.update(step=api.vault.run("main", DEPLOY)))
    thread.start()
    return thread, out


def test_ui_approval_resumes_the_waiting_step(api: Api) -> None:
    thread, out = _run_in_thread(api)
    pending = wait_for(lambda: api.client.get("/api/approvals").json()["approvals"])
    item = pending[0]
    assert item["surface"] == "proc"
    assert item["subject"] == "python scripts/deploy.py"
    assert item["branch"] == "main"
    assert api.client.get("/api/status").json()["pending_approvals"] == 1
    decided = api.client.post(
        f"/api/approvals/{item['approval_id']}", json={"approved": True, "reason": "ship it"}
    )
    assert decided.status_code == 200
    assert decided.json()["approved"] is True
    thread.join(60)
    step = out["step"]
    assert step.status == "ok", step.error
    assert step.value is not None
    assert "deployed" in step.value.text
    resolved = [e for e in api.hub.recent() if e.type == "approval.resolved"]
    assert resolved[-1].data == {
        "approval_id": item["approval_id"],
        "approved": True,
        "by": "cockpit",
        "reason": "ship it",
    }
    assert api.client.get("/api/approvals").json() == {"approvals": []}
    again = api.client.post(f"/api/approvals/{item['approval_id']}", json={"approved": True})
    assert again.status_code == 404
    assert again.json()["error"]["code"] == "FV-APR-003"


def test_ui_rejection_denies_the_step_and_spawns_nothing(api: Api) -> None:
    runner = api.vault.services.proc
    spawned = runner.spawn_count  # type: ignore[union-attr]
    thread, out = _run_in_thread(api)
    pending = wait_for(lambda: api.client.get("/api/approvals").json()["approvals"])
    api.client.post(f"/api/approvals/{pending[0]['approval_id']}", json={"approved": False})
    thread.join(60)
    assert out["step"].status == "denied"
    assert out["step"].error is not None
    assert out["step"].error["forkvault_error"] == "FV-APR-002"
    assert runner.spawn_count == spawned  # type: ignore[union-attr]
    assert api.vault.branch("main").head == api.vault.branch("main").fork_point
