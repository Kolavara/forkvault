"""Python SDK (``ForkVaultSession`` / ``@vault_tool``) and the optional MCP adapter (§20)."""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
import subprocess
import sys
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from forkvault.adapters import ForkVaultSession, ToolContext, agent_result, vault_tool
from forkvault.adapters.mcp import McpToolBridge, serve_tools
from forkvault.core.errors import BranchNotFoundError, ConfigError
from forkvault.core.exchange import HttpReply, ProcOutcome
from forkvault.core.lifecycle import StepResult
from fvhttp import MockUpstream
from fvtest import PROD_TOKEN, Project, build_p2_project, p2_environ, query, tree_hashes

SRC = Path(__file__).resolve().parents[2] / "src" / "forkvault"


@vault_tool
def edit(ctx: ToolContext, path: str, text: str) -> int:
    """Write a file in the branch workspace."""
    ctx.write_text(path, text)
    return len(text)


@vault_tool
def rename_user(ctx: ToolContext, name: str) -> int:
    return ctx.db("app").execute("UPDATE users SET name = ? WHERE id = 1", (name,)).rowcount


@pytest.fixture
def sdk_project(tmp_path: Path) -> Project:
    return build_p2_project(tmp_path / "sdk")


@pytest.fixture
def session(sdk_project: Project) -> Iterator[ForkVaultSession]:
    opened = ForkVaultSession.open(
        sdk_project.root, policy=sdk_project.policy, environ=p2_environ()
    )
    with opened:
        yield opened


# ---------------------------------------------------------------------- SDK
def test_open_initializes_once_then_reopens(sdk_project: Project) -> None:
    first = ForkVaultSession.open(sdk_project.root, policy=sdk_project.policy)
    root = first.head
    first.close()
    with ForkVaultSession.open(sdk_project.root, policy=sdk_project.policy) as again:
        assert again.head == root
        with pytest.raises(BranchNotFoundError):
            again.checkout("missing")
    missing = sdk_project.root / "nope"
    with pytest.raises(ConfigError):
        ForkVaultSession.open(missing, policy=None)
    assert not missing.exists()


def test_vault_tool_needs_an_active_session() -> None:
    with pytest.raises(ConfigError):
        edit("src/app.py", "x")


def test_tools_branches_and_parallel_sessions(
    session: ForkVaultSession, sdk_project: Project
) -> None:
    live = tree_hashes(sdk_project.root)
    result = edit("src/app.py", "print('main')\n")
    assert result.ok
    assert result.value == len("print('main')\n")
    assert edit.__doc__ == "Write a file in the branch workspace."
    trial = session.fork("trial")
    with trial.activate():
        assert edit("src/app.py", "print('trial')\n").ok
        assert rename_user("trial-user").value == 1
    assert (session.vault.workspace("main") / "src" / "app.py").read_text(encoding="utf-8") == (
        "print('main')\n"
    )
    diff = session.compare("trial")
    assert [d.path for d in diff.files] == ["src/app.py"]
    assert len(diff.db) == 1

    sessions = session.fork_many(["p1", "p2"])
    assert [s.branch for s in sessions] == ["p1", "p2"]

    def job(branch_session: ForkVaultSession) -> str:
        edit("src/app.py", f"print({branch_session.branch!r})\n")
        return branch_session.head

    heads = session.parallel({"p1": job, "p2": job})
    assert heads == {"p1": session.checkout("p1").head, "p2": session.checkout("p2").head}
    assert session.rollback(session.vault.branch("trial").fork_point).name == "main"
    assert tree_hashes(sdk_project.root) == live


def test_step_call_run_http_and_agent_results(
    session: ForkVaultSession, upstream: MockUpstream
) -> None:
    def shout(ctx: ToolContext, word: str) -> str:
        return word.upper()

    assert session.call(shout, "hi").value == "HI"
    assert session.step(lambda ctx: ctx.read_text("src/app.py"), target="peek").ok
    proc = session.run([sys.executable, "-c", "print('from sdk')"])
    proc_json = agent_result(proc)
    assert proc_json["status"] == "ok"
    value = proc_json["value"]
    assert isinstance(value, dict)
    assert (value["exit_code"], value["timed_out"]) == (0, False)
    assert str(value["stdout"]).strip() == "from sdk"
    staged = session.http("POST", f"{upstream.url}/v1/items", body=b'{"a": 1}')
    staged_json = agent_result(staged)
    assert isinstance(staged_json["value"], dict)
    assert staged_json["value"]["status"] == 202
    assert upstream.requests == []
    denied = edit("src/locked/x.py", "nope")
    denied_json = agent_result(denied)
    assert denied_json["status"] == "denied"
    assert isinstance(denied_json["error"], dict)
    assert denied_json["error"]["forkvault_error"] == "FV-POL-001"
    assert "value" not in denied_json


class _Model(BaseModel):
    x: int


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (b"\x00\x01", {"$b": "AAE="}),
        (_Model(x=1), {"x": 1}),
        ((1, "a", None, 2.5), [1, "a", None, 2.5]),
        ({1: {"k": [True]}}, {"1": {"k": [True]}}),
        (object, repr(object)),
        (
            ProcOutcome("python", 3, b"out", b"", False),
            {"exit_code": 3, "stdout": "out", "timed_out": False},
        ),
        (HttpReply(201, (), b"made"), {"status": 201, "body": "made"}),
    ],
)
def test_agent_result_values_are_plain_json(value: object, expected: object) -> None:
    assert agent_result(StepResult("ok", node_id="n", value=value))["value"] == expected


@pytest.mark.commits
def test_session_commit(session: ForkVaultSession, sdk_project: Project) -> None:
    assert rename_user("committed").ok
    assert session.commit(approved=True).outcome == "COMMITTED"
    assert query(sdk_project.db_path, "SELECT name FROM users WHERE id = 1") == [("committed",)]


# ---------------------------------------------------------------------- MCP client bridge
class FakeMcpClient:
    def __init__(self, delay: float = 0.0) -> None:
        self.calls: list[tuple[str, dict[str, Any] | None]] = []
        self._delay = delay

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> object:
        self.calls.append((name, arguments))
        await asyncio.sleep(self._delay)
        if name == "fail":
            return {"isError": True, "content": [{"type": "text", "text": "boom"}]}
        if name == "model":
            return _Model(x=7)
        if name == "opaque":
            return object()
        return {"content": [{"type": "text", "text": f"{name}:{arguments}"}]}


async def test_mcp_bridge_steps_every_call(session: ForkVaultSession) -> None:
    client = FakeMcpClient()
    bridge = McpToolBridge(session, client, server="files")
    before = session.head
    ok = await bridge.call_tool("search", {"q": "readme"})
    assert ok.status == "ok"
    assert ok.node_id is not None
    assert ok.node_id != before
    assert ok.value == {"content": [{"type": "text", "text": "search:{'q': 'readme'}"}]}
    node = session.vault.node(ok.node_id)
    assert node.step is not None
    assert node.step.action.target == "mcp:files/search"
    failed = await bridge.call_tool("fail")
    assert failed.status == "tool_error"
    assert (await bridge.call_tool("model")).value == {"x": 7}
    assert isinstance((await bridge.call_tool("opaque")).value, str)
    log = session.vault.services.layout.runs / session.vault.run_id / "events.jsonl"
    events = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    adapters = [e["data"]["adapter"] for e in events if e["type"] == "action.intercepted"]
    assert adapters == ["mcp"] * 4


async def test_mcp_bridge_intercepts_before_the_remote_call(session: ForkVaultSession) -> None:
    client = FakeMcpClient()
    bridge = McpToolBridge(session, client, server="files")
    denied = await bridge.call_tool("upload", {"token": PROD_TOKEN})
    assert denied.status == "denied"
    assert client.calls == []  # the secret never reached the MCP server


async def test_mcp_bridge_timeout_is_a_tool_error(session: ForkVaultSession) -> None:
    bridge = McpToolBridge(session, FakeMcpClient(delay=5), server="slow", timeout_seconds=0.1)
    result = await bridge.call_tool("search", {})
    assert result.status == "tool_error"
    assert result.error is not None
    assert result.error["tool_error"] == "TimeoutError"


# ---------------------------------------------------------------------- MCP server direction
class FakeFastMCP:
    def __init__(self, name: str) -> None:
        self.name = name
        self.tools: dict[str, tuple[Any, str]] = {}

    def add_tool(self, fn: Any, *, name: str, description: str) -> None:
        self.tools[name] = (fn, description)


def _install_fake_mcp(monkeypatch: pytest.MonkeyPatch) -> None:
    fastmcp = types.ModuleType("mcp.server.fastmcp")
    fastmcp.FastMCP = FakeFastMCP  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "mcp", types.ModuleType("mcp"))
    monkeypatch.setitem(sys.modules, "mcp.server", types.ModuleType("mcp.server"))
    monkeypatch.setitem(sys.modules, "mcp.server.fastmcp", fastmcp)


def test_serve_tools_exposes_vault_tools(
    session: ForkVaultSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_mcp(monkeypatch)
    server = serve_tools(session, [edit, rename_user], name="vault")
    assert server.name == "vault"
    handler, description = server.tools["edit"]
    assert description == "Write a file in the branch workspace."
    assert list(inspect.signature(handler).parameters) == ["path", "text"]
    assert "ctx" not in handler.__annotations__
    out = handler("src/app.py", text="print('mcp')\n")
    assert out["status"] == "ok"
    assert out["value"] == len("print('mcp')\n")
    assert server.tools["rename_user"][0]("via-mcp")["value"] == 1


def test_serve_tools_without_the_extra(
    session: ForkVaultSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "mcp.server.fastmcp", None)
    with pytest.raises(ConfigError, match=r"forkvault\[mcp\]"):
        serve_tools(session, [edit])


def test_core_never_imports_mcp_or_surface_adapters() -> None:
    code = (
        "import sys, forkvault, forkvault.core.vault, forkvault.adapters, forkvault.adapters.mcp, "
        "forkvault.server.app; "
        "bad = sorted(m for m in sys.modules if m == 'mcp' or m.startswith('mcp.')); "
        "print(bad); sys.exit(1 if bad else 0)"
    )
    argv = [sys.executable, "-c", code]
    done = subprocess.run(argv, capture_output=True, text=True, check=False)  # noqa: S603
    assert done.returncode == 0, done.stdout + done.stderr
    forbidden = (
        "forkvault.adapters",
        "forkvault.server",
        "forkvault.egress",
        "forkvault.proc",
        "mcp",
    )
    for path in sorted((SRC / "core").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                assert not name.startswith(forbidden), f"{path.name} imports {name}"
