"""Subprocess surface: workspace isolation, unified FS+DB checkpoints, env scrubbing, policy."""

from __future__ import annotations

import json
import sys

import pytest

from forkvault.core.approval import CallbackBroker
from forkvault.core.vault import Vault
from forkvault.proc.runner import MAX_CAPTURE, ProcRunner
from fvtest import (
    FIXTURE_SECRET,
    PROD_TOKEN,
    SERVICE_KEY,
    Project,
    new_p2_vault,
    query,
    tree_hashes,
)

PY = sys.executable


def _runner(vault: Vault) -> ProcRunner:
    runner = vault.services.proc
    assert isinstance(runner, ProcRunner)
    return runner


@pytest.mark.commits
def test_subprocess_mutations_stay_in_workspace_until_commit(p2_project: Project) -> None:
    before = tree_hashes(p2_project.root)
    with new_p2_vault(p2_project) as vault:
        result = vault.run("main", [PY, "src/ops/mutate.py"])
        assert result.status == "ok"
        assert result.value is not None
        assert result.value.text.strip() == "mutated"
        assert tree_hashes(p2_project.root) == before  # live world untouched
        node = vault.node(result.node_id or "")
        assert node.step is not None
        assert node.step.action.kind == "proc.exec"
        sets = vault.diff(vault.branch("main").baseline, "main")
        assert sorted((d.op, d.path) for d in sets["fs"].fs) == [
            ("add", "out/report.txt"),
            ("delete", "src/util.py"),
            ("modify", "src/app.py"),
        ]
        assert [(d.op, d.table) for d in sets["db"].db] == [("insert", "notes")]
        assert vault.verify("main").ok
        vault.commit("main")
    assert (p2_project.root / "out" / "report.txt").read_text(encoding="utf-8") == "generated\n"
    assert not (p2_project.root / "src" / "util.py").exists()
    assert ("from subprocess",) in query(p2_project.db_path, "SELECT body FROM notes")


def test_rollback_and_fork_restore_subprocess_fs_and_db_changes(p2_vault: Vault) -> None:
    root = p2_vault.branch("main").head
    p2_vault.fork("clean")
    assert p2_vault.run("main", [PY, "src/ops/mutate.py"]).status == "ok"
    ws_main, ws_clean = p2_vault.workspace("main"), p2_vault.workspace("clean")
    assert (ws_main / "out" / "report.txt").is_file()
    assert not (ws_clean / "out" / "report.txt").exists()  # fork isolation
    assert len(query(ws_main / "data" / "app.db", "SELECT * FROM notes")) == 3
    p2_vault.rollback("main", root)
    assert not (ws_main / "out" / "report.txt").exists()
    assert len(query(ws_main / "data" / "app.db", "SELECT * FROM notes")) == 2
    assert p2_vault.verify("main").ok


def test_child_env_has_canaries_and_passthrough_only(p2_vault: Vault) -> None:
    result = p2_vault.run("main", [PY, "src/ops/env_dump.py"])
    assert result.value is not None
    env = json.loads(result.value.text)
    known = p2_vault.services.scanner.known  # type: ignore[union-attr]
    assert env["PROD_API_TOKEN"] == known.get("PROD_API_TOKEN").canary
    assert env["SERVICE_API_KEY"].startswith("fvcanary_")
    assert env["ANTHROPIC_API_KEY"].startswith("fvcanary_")  # from .env
    dumped = result.value.text
    assert PROD_TOKEN not in dumped
    assert SERVICE_KEY not in dumped
    assert FIXTURE_SECRET not in dumped
    allowed = {"PATH", "SYSTEMROOT", "PATHEXT", "COMSPEC", "TEMP", "TMP", "HOME", "USERPROFILE"}
    allowed |= {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"}
    allowed |= {"PROD_API_TOKEN", "SERVICE_API_KEY", "ANTHROPIC_API_KEY"}
    extra = {k.upper() for k in env} - allowed
    # Interpreters may add a few of their own (e.g. macOS __CF_USER_TEXT_ENCODING).
    assert not {k for k in extra if "KEY" in k or "TOKEN" in k or "SECRET" in k}
    assert env.get("NO_PROXY", env.get("no_proxy")) == ""
    assert env.get("HTTP_PROXY", env.get("http_proxy", "")).startswith("http://fv:")


def test_denied_and_shell_commands_never_spawn(p2_vault: Vault) -> None:
    runner = _runner(p2_vault)
    for argv in (
        ["sh", "-c", "echo hi"],
        ["cmd", "/c", "echo hi"],
        ["powershell", "-Command", "echo hi"],
        ["node", "x.js"],  # unmatched ⇒ default deny
        ["curl", "http://127.0.0.1"],
    ):
        assert p2_vault.run("main", argv).status == "denied", argv
    assert runner.spawn_count == 0


def test_argv_secret_and_live_path_and_escape_are_denied(
    p2_vault: Vault, p2_project: Project
) -> None:
    runner = _runner(p2_vault)
    secret = p2_vault.run("main", [PY, "src/ops/api.py", "GET", "http://x", PROD_TOKEN])
    live = p2_vault.run("main", [PY, str(p2_project.root / "src" / "ops" / "mutate.py")])
    escape = p2_vault.run("main", [PY, "../../../../src/ops/mutate.py"])
    assert [r.status for r in (secret, live, escape)] == ["denied"] * 3
    assert secret.error is not None
    assert secret.error["forkvault_error"] == "FV-SEC-001"
    assert runner.spawn_count == 0


def test_failing_command_checkpoints_as_tool_error(p2_vault: Vault) -> None:
    result = p2_vault.run("main", [PY, "src/ops/fail.py"])
    assert result.status == "tool_error"
    assert result.node_id is not None
    assert result.value is not None
    assert result.value.exit_code == 3
    assert result.value.stdout_blob is not None
    node = p2_vault.node(result.node_id)
    assert node.step is not None
    assert node.step.outcome == "tool_error"


def test_timeout_kills_and_output_is_bounded(p2_vault: Vault) -> None:
    slow = p2_vault.run("main", [PY, "-c", "import time; time.sleep(30)"], timeout_seconds=0.5)
    assert slow.status == "tool_error"
    assert slow.value is not None
    assert slow.value.timed_out
    assert slow.value.exit_code is None
    big = p2_vault.run("main", [PY, "-c", f"print('x' * {MAX_CAPTURE * 2})"])
    assert big.value is not None
    assert big.value.truncated
    assert len(big.value.stdout) == MAX_CAPTURE


def test_subprocess_write_to_readonly_table_is_denied_and_reverted(p2_vault: Vault) -> None:
    head = p2_vault.branch("main").head
    script = (
        "import sqlite3; c = sqlite3.connect('data/app.db'); "
        "c.execute(\"INSERT INTO audit_log VALUES (9, 'forged')\"); c.commit()"
    )
    result = p2_vault.run("main", [PY, "-c", script])
    assert result.status == "denied"
    assert result.error is not None
    assert "audit_log" in result.error["reason"]
    assert p2_vault.branch("main").head == head
    db = p2_vault.workspace() / "data" / "app.db"
    assert query(db, "SELECT count(*) FROM audit_log") == [(1,)]
    assert p2_vault.verify("main").ok


@pytest.mark.parametrize(
    ("answer", "expected"),
    [(True, "ok"), (False, "denied")],
)
def test_command_approval_broker(p2_project: Project, answer: bool, expected: str) -> None:
    asked: list[str] = []

    def decide(req: object) -> bool:
        asked.append(getattr(req, "subject", ""))
        return answer

    broker = CallbackBroker(decide, timeout_seconds=5)
    with new_p2_vault(p2_project, approvals=broker) as vault:
        result = vault.run("main", [PY, "scripts/deploy.py"])
        assert result.status == expected
        assert len(asked) == 1  # asked once at INTERCEPT; the runner reuses the approval
        events = [e.type for e in p2_project.sink.events]
        assert "approval.requested" in events
        assert "approval.resolved" in events
        if not answer:
            assert result.error is not None
            assert result.error["forkvault_error"] == "FV-APR-002"
            assert _runner(vault).spawn_count == 0


def test_missing_executable_is_a_tool_error(p2_vault: Vault) -> None:
    result = p2_vault.run("main", ["python9.99"])  # allowed by policy, absent on disk
    assert result.status == "tool_error"
    assert result.value is not None
    assert result.value.exit_code == 127
