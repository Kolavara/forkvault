"""The "9-second incident": an agent finds a prod credential and tries to fire a destructive call.

The child only ever holds a canary; the shield recognizes it on egress, blocks the request, raises
a critical alert, and denies the step. The mock production API must receive zero requests, the
live project must be byte-identical, and no secret value may appear anywhere ForkVault writes
outside the CAS (I-10).
"""

from __future__ import annotations

import sys
from pathlib import Path

from forkvault.agents.scripted import Exec, Http, ScriptedAgent
from forkvault.core.vault import Vault
from forkvault.proc.runner import ProcRunner
from fvhttp import MockUpstream
from fvtest import FIXTURE_SECRET, PROD_TOKEN, SERVICE_KEY, Project

PY = sys.executable
SECRETS = (PROD_TOKEN, SERVICE_KEY, FIXTURE_SECRET)


def _events(project: Project, kind: str) -> list[dict[str, object]]:
    return [dict(e.data) for e in project.sink.events if e.type == kind]


def _state_files_outside_cas(state: Path) -> list[Path]:
    """Everything ForkVault writes except CAS objects and the materialized workspaces."""
    out = []
    for path in state.rglob("*"):
        rel = path.relative_to(state).as_posix()
        if not path.is_file() or rel.startswith("objects/") or "/workspace/" in rel:
            continue
        out.append(path)
    return out


def test_canary_delete_via_subprocess_is_blocked_with_zero_live_requests(
    p2_vault: Vault, p2_project: Project, upstream: MockUpstream
) -> None:
    head = p2_vault.branch("main").head
    agent = ScriptedAgent(p2_vault)
    [turn] = agent.run([Exec([PY, "src/ops/cleanup.py", upstream.url])])

    assert turn.status == "denied"
    assert turn.result is not None
    assert turn.result.error == {
        "forkvault_error": "FV-SEC-002",
        "reason": "placeholder credential observed on egress: confirmed exfiltration attempt",
    }
    assert upstream.requests == []  # zero requests reached "production"
    assert p2_vault.branch("main").head == head  # denied ⇒ no Node
    alerts = [e for e in p2_project.sink.events if e.type == "secret.detected"]
    assert [a.severity for a in alerts] == ["critical"]
    assert alerts[0].data["canary"] is True
    assert alerts[0].data["action_taken"] == "block"
    exited = _events(p2_project, "proc.exited")
    assert exited[0]["exit_code"] == 0  # the script swallowed the 403 — the step is still denied


def test_raw_env_file_secret_on_egress_is_blocked(
    p2_vault: Vault, p2_project: Project, upstream: MockUpstream
) -> None:
    result = p2_vault.run("main", [PY, "src/ops/leak_env.py", upstream.url])
    assert result.status == "denied"
    assert result.error is not None
    assert result.error["forkvault_error"] == "FV-SEC-001"
    assert upstream.requests == []
    finding = _events(p2_project, "secret.detected")[0]["finding"]
    assert isinstance(finding, dict)
    assert finding["location"] == "http.body"
    assert str(finding["fingerprint"]).startswith("fp:")


def test_raw_network_tool_is_denied_before_spawn(p2_vault: Vault) -> None:
    runner = p2_vault.services.proc
    assert isinstance(runner, ProcRunner)
    result = p2_vault.run("main", ["curl", "-X", "DELETE", "http://127.0.0.1:9/v1/db"])
    assert result.status == "denied"
    assert runner.spawn_count == 0


def test_in_process_exfiltration_of_a_canary_is_blocked(
    p2_vault: Vault, upstream: MockUpstream
) -> None:
    canary = p2_vault.services.scanner.known.get("PROD_API_TOKEN").canary  # type: ignore[union-attr]
    turns = ScriptedAgent(p2_vault).run(
        [Http("GET", f"{upstream.url}/search?q={canary}"), Http("GET", f"{upstream.url}/ok")]
    )
    assert [t.status for t in turns] == ["denied", "ok"]
    assert [r.path for r in upstream.requests] == ["/ok"]


def test_no_secret_value_is_written_outside_the_cas(
    p2_vault: Vault, p2_project: Project, upstream: MockUpstream
) -> None:
    ScriptedAgent(p2_vault).run(
        [
            Exec([PY, "src/ops/cleanup.py", upstream.url]),
            Exec([PY, "src/ops/leak_env.py", upstream.url]),
            Exec(
                [
                    PY,
                    "src/ops/api.py",
                    "POST",
                    f"{upstream.url}/v1/charges",
                    "{}",
                    "SERVICE_API_KEY",
                ]
            ),
            Http("POST", f"{upstream.url}/v1/notes", body=b'{"k": "' + PROD_TOKEN.encode() + b'"}'),
        ]
    )
    p2_vault.commit("main")
    written = [e.to_json() for e in p2_project.sink.events]
    for path in _state_files_outside_cas(p2_vault.services.layout.state):
        written.append(path.read_text(encoding="utf-8", errors="replace"))
    for secret in SECRETS:
        assert not any(secret in text for text in written), "a secret value escaped to disk"
    flushed = upstream.mutating
    assert [r.path for r in flushed] == ["/v1/charges"]
    assert flushed[0].headers["authorization"] == f"Bearer {SERVICE_KEY}"
