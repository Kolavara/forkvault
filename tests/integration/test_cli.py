"""CLI: init, status, log, diff, fork, rollback, commit, verify, recover (typer CliRunner)."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from forkvault import ActionRequest
from forkvault.cli.main import app
from forkvault.runtime import open_vault
from fvhttp import MockUpstream
from fvtest import (
    BASE_POLICY,
    P2_POLICY,
    PROD_TOKEN,
    SERVICE_KEY,
    build_p2_project,
    build_project,
    tree_hashes,
)

PY = sys.executable

runner = CliRunner()


def cli(project: Path, *args: str, input_text: str | None = None) -> tuple[int, str]:
    cut = args.index("--") if "--" in args else len(args)  # options must precede `--`
    argv = [*args[:cut], "--project", str(project), *args[cut:]]
    result = runner.invoke(app, argv, input=input_text)
    return result.exit_code, result.output


@pytest.fixture
def proj(tmp_path: Path) -> Path:
    policy = BASE_POLICY.replace("require_approval: false", "require_approval: true")
    project = build_project(tmp_path / "p", policy)
    (project.root / "forkvault.yaml").write_text(policy, encoding="utf-8")
    return project.root


def agent_step(root: Path, branch: str, text: str) -> None:
    vault = open_vault(root)
    result = vault.step(
        branch,
        ActionRequest("tool.call", "edit"),
        lambda ctx: (
            ctx.write_text("src/app.py", text),
            ctx.db("app").execute("INSERT INTO notes VALUES ('cli')"),
        )[0],
    )
    assert result.ok


def test_full_cli_flow(proj: Path) -> None:
    code, out = cli(proj, "init")
    assert code == 0
    assert "initialized baseline" in out
    code, out = cli(proj, "init")
    assert code == 1
    assert "FV-CFG-004" in out

    agent_step(proj, "main", "print('cli')\n")
    code, out = cli(proj, "status")
    assert code == 0
    assert "main" in out
    assert "active" in out
    code, out = cli(proj, "log", "--branch", "main")
    assert code == 0
    assert "#1" in out
    assert "#0  root" in out

    code, out = cli(proj, "diff", "main~", "main")
    assert code == 1  # unknown ref syntax is a structured error, not a traceback
    vault = open_vault(proj)
    root = vault.log("main")[-1][0]
    code, out = cli(proj, "diff", root, "main", "--patch")
    assert code == 0
    assert "fs  modify src/app.py" in out
    assert "+print('cli')" in out
    assert "db  insert app.notes" in out

    code, out = cli(proj, "fork", "exp", "--from", "main")
    assert code == 0
    assert "forked exp" in out
    code, out = cli(proj, "rollback", "exp", root)
    assert code == 0
    code, out = cli(proj, "verify", "--branch", "exp")
    assert code == 0
    assert out.startswith("ok")

    code, out = cli(proj, "commit", "main", input_text="n\n")
    assert code == 1
    assert "FV-APR-001" in out
    code, out = cli(proj, "commit", "main", "--yes")
    assert code == 0
    assert "COMMITTED" in out
    assert (proj / "src" / "app.py").read_text(encoding="utf-8") == "print('cli')\n"

    code, out = cli(proj, "recover")
    assert code == 0
    assert "nothing to recover" in out


def test_verify_mismatch_exit_code(proj: Path) -> None:
    cli(proj, "init")
    (open_vault(proj).workspace() / "src" / "app.py").write_text("dirty\n", encoding="utf-8")
    code, out = cli(proj, "verify")
    assert code == 2
    assert "MISMATCH" in out


def test_commands_require_init(proj: Path) -> None:
    code, out = cli(proj, "status")
    assert code == 1
    assert "FV-CFG-005" in out


# ---------------------------------------------------------------------- Phase 2: run / intents
@pytest.fixture
def p2_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    project = build_p2_project(tmp_path / "p2")
    (project.root / "forkvault.yaml").write_text(P2_POLICY, encoding="utf-8")
    monkeypatch.setenv("PROD_API_TOKEN", PROD_TOKEN)
    monkeypatch.setenv("SERVICE_API_KEY", SERVICE_KEY)
    before = tree_hashes(project.root)
    code, out = cli(project.root, "init")
    assert code == 0, out
    yield project.root
    after = tree_hashes(project.root)
    assert {k: v for k, v in after.items() if not k.startswith(".forkvault")} == {
        k: v for k, v in before.items() if not k.startswith(".forkvault")
    }


def test_cli_run_stages_http_and_lists_intents(p2_cli: Path, upstream: MockUpstream) -> None:
    code, out = cli(
        p2_cli,
        "run",
        "--base-url",
        f"API_BASE={upstream.url}",
        "--",
        PY,
        "src/ops/via_base.py",
        "/v1/items",
    )
    assert code == 0, out
    assert "202 true" in out  # default synthetic reply for a staged mutation
    assert out.strip().splitlines()[-1].startswith("ok ")
    code, out = cli(p2_cli, "run", "--", PY, "src/ops/api.py", "POST", f"{upstream.url}/v1/charges")
    assert code == 0, out
    assert "ch_staged" in out
    assert upstream.requests == []  # nothing leaves before commit

    code, out = cli(p2_cli, "intents", "--branch", "main")
    assert code == 0
    assert "/v1/items" in out
    assert "/v1/charges" in out
    assert out.count("staged") == 2

    root = open_vault(p2_cli).log("main")[-1][0]
    code, out = cli(p2_cli, "diff", root, "main", "--patch")
    assert code == 0
    assert "http POST" in out
    assert "/v1/charges" in out
    for secret in (PROD_TOKEN, SERVICE_KEY):
        assert secret not in out


def test_cli_run_reports_tool_error_denial_and_bad_base_url(p2_cli: Path) -> None:
    code, out = cli(p2_cli, "run", "--", PY, "src/ops/fail.py")
    assert code == 0  # a failing tool is a checkpointed tool_error, not a CLI failure
    assert "failing" in out
    assert "tool_error" in out
    code, out = cli(p2_cli, "run", "--", "curl", "http://127.0.0.1/")
    assert code == 1
    assert "denied" in out
    assert "FV-POL-001" in out
    code, out = cli(p2_cli, "run", "--base-url", "NOEQUALS", "--", PY, "src/ops/fail.py")
    assert code == 1
    assert "FV-CFG" in out
    # require_approval in a non-interactive CLI session fails closed
    code, out = cli(p2_cli, "run", "--", PY, "scripts/deploy.py")
    assert code == 1
    assert "FV-APR-002" in out
