"""Step lifecycle: START → INTERCEPT → STAGE → CHECKPOINT; denied/aborted steps create no Node."""

from __future__ import annotations

from pathlib import Path

import pytest

from forkvault import ActionRequest, ToolContext, Vault
from forkvault.core.errors import BranchStateError
from forkvault.policy import load_policy_text
from forkvault.telemetry import EventEnvelope, validate_data
from fvtest import FIXTURE_SECRET, Project, build_project, new_vault


def call(name: str) -> ActionRequest:
    return ActionRequest(kind="tool.call", target=name)


def test_ok_step_creates_node_with_deltas(vault: Vault) -> None:
    root = vault.branch("main").head

    def tool(ctx: ToolContext) -> int:
        ctx.write_text("src/new.py", "Y = 2\n")
        ctx.db("app").execute("INSERT INTO users (name) VALUES ('cy')")
        return 7

    result = vault.step("main", call("tool"), tool)
    assert result.ok
    assert result.value == 7
    assert result.node_id == vault.branch("main").head != root
    node = vault.node(result.node_id)
    assert node.parents == (root,)
    assert node.step is not None
    assert node.step.seq == 1
    assert node.step.outcome == "ok"
    deltas = vault.diff(root, result.node_id)
    assert [(d.op, d.path) for d in deltas["fs"].fs] == [("add", "src/new.py")]
    assert [(d.op, d.table) for d in deltas["db"].db] == [("insert", "users")]
    assert vault.verify("main").ok


def test_seq_is_monotonic(vault: Vault) -> None:
    for i in range(3):
        result = vault.step(
            "main", call(f"t{i}"), lambda ctx, i=i: ctx.write_text("src/a.txt", str(i))
        )
        assert result.ok
    seqs = [node.seq for _, node in vault.log("main")]
    assert seqs == [3, 2, 1, 0]


def test_precheck_denied_write_creates_no_node(vault: Vault) -> None:
    head = vault.branch("main").head
    result = vault.step("main", call("bad"), lambda ctx: ctx.write_text("src/locked/x.py", "x"))
    assert result.status == "denied"
    assert result.error is not None
    assert result.error["forkvault_error"] == "FV-POL-001"
    assert vault.branch("main").head == head
    assert not (vault.workspace() / "src" / "locked").exists()


def test_posthoc_denied_write_aborts_and_restores_workspace(vault: Vault) -> None:
    head = vault.branch("main").head

    def sneaky(ctx: ToolContext) -> None:
        ctx.write_text("src/fine.py", "ok\n")  # allowed, but the whole step must be undone
        ctx.path("notes.txt").write_text("outside allow_write", encoding="utf-8")

    result = vault.step("main", call("sneaky"), sneaky)
    assert result.status == "denied"
    assert vault.branch("main").head == head
    assert not (vault.workspace() / "notes.txt").exists()
    assert not (vault.workspace() / "src" / "fine.py").exists()
    assert vault.verify("main").ok


def test_intercept_denies_fs_write_action_and_unsupported_kinds(vault: Vault) -> None:
    head = vault.branch("main").head
    denied = vault.step("main", ActionRequest("fs.write", "../escape"), lambda ctx: None)
    assert denied.status == "denied"
    http = vault.step("main", ActionRequest("http.request", "https://x"), lambda ctx: None)
    assert http.status == "denied"
    assert vault.branch("main").head == head


def test_proc_exec_intercept_uses_command_policy(vault: Vault) -> None:
    head = vault.branch("main").head
    result = vault.step(
        "main", ActionRequest("proc.exec", "sh -c", {"argv": ["sh", "-c", "ls"]}), lambda c: None
    )
    assert result.status == "denied"
    malformed = vault.step("main", ActionRequest("proc.exec", "x", {"argv": "ls"}), lambda c: None)
    assert malformed.status == "denied"
    assert vault.branch("main").head == head


def test_tool_error_checkpoints_and_keeps_state(vault: Vault) -> None:
    def failing(ctx: ToolContext) -> None:
        ctx.write_text("src/partial.py", "half\n")
        raise RuntimeError("tests failed")

    result = vault.step("main", call("failing"), failing)
    assert result.status == "tool_error"
    assert result.error == {"tool_error": "RuntimeError", "message": "tests failed"}
    node = vault.node(vault.branch("main").head)
    assert node.step is not None
    assert node.step.outcome == "tool_error"
    assert (vault.workspace() / "src" / "partial.py").read_text(encoding="utf-8") == "half\n"


def test_oversize_file_is_denied(vault: Vault) -> None:
    head = vault.branch("main").head
    result = vault.step(
        "main", call("big"), lambda ctx: ctx.write_bytes("src/big.bin", b"x" * 5000)
    )
    assert result.status == "denied"
    direct = vault.step(
        "main", call("big2"), lambda ctx: ctx.path("src/big.bin").write_bytes(b"x" * 5000)
    )
    assert direct.status == "denied"
    assert vault.branch("main").head == head


def test_deny_read(vault: Vault) -> None:
    result = vault.step("main", call("peek"), lambda ctx: ctx.read_text(".env"))
    assert result.status == "denied"
    ok = vault.step("main", call("read"), lambda ctx: ctx.read_text("src/util.py"))
    assert ok.value == "X = 1\n"


def test_tool_decorator(vault: Vault) -> None:
    @vault.tool("main")
    def write_file(ctx: ToolContext, rel: str, text: str) -> str:
        ctx.write_text(rel, text)
        return rel

    result = write_file("src/deco.py", text="Z = 3\n")
    assert result.ok
    assert result.value == "src/deco.py"
    node = vault.node(result.node_id or "")
    assert node.step is not None
    assert node.step.action.target == "write_file"


def test_budget_halts_branch(tmp_path: Path) -> None:
    policy = "version: 1\nbudget: {max_steps: 2}\ncommit: {require_approval: false}\n"
    project = build_project(tmp_path / "p", policy, with_db=False)
    vault = new_vault(project)
    assert vault.step("main", call("a"), lambda ctx: None).ok
    assert vault.step("main", call("b"), lambda ctx: None).ok
    halted = vault.step("main", call("c"), lambda ctx: None)
    assert halted.status == "halted"
    assert vault.branch("main").status == "halted"
    with pytest.raises(BranchStateError):
        vault.step("main", call("d"), lambda ctx: None)
    types = [e.type for e in project.sink.events]
    assert "budget.exceeded" in types
    assert "branch.status_changed" in types


def test_events_are_gap_free_valid_and_secret_free(project: Project, vault: Vault) -> None:
    vault.step("main", call("a"), lambda ctx: ctx.write_text("src/s.py", FIXTURE_SECRET))
    vault.step("main", call("b"), lambda ctx: ctx.read_text(".env"))
    vault.step("main", call("c"), lambda ctx: 1 / 0)
    events = project.sink.events
    assert [e.seq for e in events] == list(range(1, len(events) + 1))
    assert len({e.event_id for e in events}) == len(events)
    for event in events:
        validate_data(event.type, event.data)
        assert EventEnvelope.model_validate_json(event.to_json()) == event
    jsonl = next((vault.root / ".forkvault" / "runs").rglob("events.jsonl"))
    assert FIXTURE_SECRET not in jsonl.read_text(encoding="utf-8")
    # I-10: only CAS blobs and workspace copies of project files may hold the secret.
    for path in (vault.root / ".forkvault").rglob("*"):
        if path.is_file() and not {"objects", "workspace"} & set(path.parts):
            assert FIXTURE_SECRET.encode() not in path.read_bytes(), path


def test_default_policy_vault_without_databases(tmp_path: Path) -> None:
    project = build_project(tmp_path / "p", "version: 1\n", with_db=False)
    project.policy = load_policy_text("version: 1\n")
    vault = new_vault(project)
    result = vault.step("main", call("w"), lambda ctx: ctx.write_text("anything.txt", "x"))
    assert result.ok
    assert vault.verify().ok
