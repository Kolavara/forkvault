"""CLI: init, status, log, diff, fork, rollback, commit, verify, recover (typer CliRunner)."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from forkvault import ActionRequest
from forkvault.cli.main import app
from forkvault.runtime import open_vault
from fvtest import BASE_POLICY, build_project

runner = CliRunner()


def cli(project: Path, *args: str, input_text: str | None = None) -> tuple[int, str]:
    result = runner.invoke(app, [*args, "--project", str(project)], input=input_text)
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
