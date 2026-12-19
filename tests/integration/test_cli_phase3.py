"""CLI: ``compare``, ``serve`` (uvicorn stubbed), and ``openapi`` (§20)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from forkvault.cli.main import app
from forkvault.runtime import open_vault
from forkvault.server import launch
from fvtest import BASE_POLICY, build_project, tree_hashes

runner = CliRunner()


def cli(*args: str) -> tuple[int, str]:
    result = runner.invoke(app, list(args))
    return result.exit_code, result.output


@pytest.fixture
def proj(tmp_path: Path) -> Path:
    project = build_project(tmp_path / "cli3", BASE_POLICY)
    (project.root / "forkvault.yaml").write_text(BASE_POLICY, encoding="utf-8")
    root = project.root
    assert cli("init", "--project", str(root))[0] == 0
    return root


def _edit(root: Path, branch: str, text: str, sql: str | None = None) -> None:
    with open_vault(root) as vault:
        vault.tool(branch)(lambda ctx: ctx.write_text("src/app.py", text))()
        if sql:
            vault.tool(branch)(lambda ctx: ctx.db("app").execute(sql))()


def test_compare_prints_a_unified_cross_branch_diff(proj: Path) -> None:
    live = tree_hashes(proj)
    assert cli("fork", "a", "--project", str(proj))[0] == 0
    assert cli("fork", "b", "--project", str(proj))[0] == 0
    _edit(proj, "a", "print('a')\n", "DELETE FROM notes WHERE rowid = 1")
    _edit(proj, "b", "print('b')\n")
    code, out = cli("compare", "a", "b", "--patch", "--project", str(proj))
    assert code == 0, out
    assert "merge base" in out
    assert "fs   modify src/app.py" in out
    assert "+print('b')" in out
    assert "db   insert app.notes" in out
    assert "http shared intents: 0" in out
    code, out = cli("compare", "a", "a", "--project", str(proj))
    assert "no differences" in out
    code, out = cli("compare", "a", "ghost", "--project", str(proj))
    assert code == 1
    assert "FV-BR-005" in out
    assert tree_hashes(proj) == live


def test_serve_wires_state_and_runs_uvicorn(proj: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_run(app: Any, *, host: str, port: int, log_level: str) -> None:
        state = app.state.fv
        seen.update(host=host, port=port, token=state.token, branch=state.active_branch)
        seen["queue"] = type(state.vault.services.approvals.broker).__name__
        seen["origins"] = state.allowed_origins

    monkeypatch.setattr(launch.uvicorn, "run", fake_run)
    code, out = cli("serve", "--port", "9001", "--token", "tok123", "--project", str(proj))
    assert code == 0, out
    assert "bearer token: tok123" in out
    assert seen["host"] == "127.0.0.1"
    assert seen["port"] == 9001
    assert seen["token"] == "tok123"
    assert seen["queue"] == "QueueBroker"
    assert "http://127.0.0.1:9001" in seen["origins"]
    code, out = cli("serve", "--project", str(proj))
    assert code == 0
    assert len(out.split("bearer token: ")[1].strip()) == 32


def test_serve_prints_a_tokenized_cockpit_url_when_the_build_exists(
    proj: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(launch.uvicorn, "run", lambda *a, **k: None)
    dist = tmp_path / "dist"
    args = ("serve", "--port", "9002", "--token", "tok/1", "--project", str(proj))
    code, out = cli(*args, "--static-dir", str(dist))
    assert code == 0, out
    assert "Cockpit UI not built" in out
    dist.mkdir()
    code, out = cli(*args, "--static-dir", str(dist))
    assert code == 0, out
    assert "Cockpit: http://127.0.0.1:9002/#token=tok%2F1" in out


def test_cockpit_url_keeps_the_token_in_the_fragment() -> None:
    assert launch.cockpit_url("::1", 8765, "abc") == "http://[::1]:8765/#token=abc"
    assert launch.cockpit_url("localhost", 1, "a b") == "http://localhost:1/#token=a%20b"


@pytest.mark.parametrize("host", ["0.0.0.0", "example.com", "10.0.0.5"])  # noqa: S104
def test_serve_refuses_non_loopback_hosts(proj: Path, host: str) -> None:
    code, out = cli("serve", "--host", host, "--project", str(proj))
    assert code == 1
    assert "FV-CFG-002" in out


def test_serve_rejects_unknown_branch_and_accepts_ipv6_loopback(
    proj: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, out = cli("serve", "--branch", "ghost", "--project", str(proj))
    assert code == 1
    assert "FV-BR-004" in out
    monkeypatch.setattr(launch.uvicorn, "run", lambda *a, **k: None)
    assert cli("serve", "--host", "::1", "--project", str(proj))[0] == 0
    assert cli("serve", "--host", "localhost", "--project", str(proj))[0] == 0


def test_openapi_command_writes_the_spec(tmp_path: Path) -> None:
    out = tmp_path / "api.json"
    code, text = cli("openapi", "--out", str(out))
    assert code == 0
    assert "wrote" in text
    repo_spec = Path(__file__).resolve().parents[2] / "docs" / "openapi.json"
    assert out.read_text(encoding="utf-8") == repo_spec.read_text(encoding="utf-8")
