"""Optional thin MCP adapter (ARCHITECTURE §13, §20). ``core`` never imports this module, and this
module imports the ``mcp`` package lazily, only inside :func:`serve_tools`.

Two directions:

- **Client** (:class:`McpToolBridge`): every call an agent makes to an MCP server's tool becomes
  one ForkVault step: INTERCEPT (policy, secret scan of the arguments, budget step count),
  telemetry, and a checkpoint of whatever the branch sandbox saw. The remote server's *own* side
  effects are outside the trust boundary (§0.3) unless that server itself runs under
  ``vault.run`` (subprocess surface, staging proxy).
- **Server** (:func:`serve_tools`): exposes ``@vault_tool`` functions over MCP, so any MCP host
  drives them inside the sandbox; each call is one transactional step on the session's branch.
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import json
from collections.abc import Callable, Coroutine, Sequence
from typing import Any, Protocol

from pydantic import BaseModel, JsonValue

from forkvault.adapters.session import ForkVaultSession, VaultTool, agent_result
from forkvault.core.context import ToolContext
from forkvault.core.errors import ConfigError
from forkvault.core.lifecycle import ActionRequest, StepResult


class McpClient(Protocol):
    """The subset of ``mcp.ClientSession`` the bridge needs."""

    def call_tool(
        self, name: str, arguments: dict[str, Any] | None = None
    ) -> Coroutine[Any, Any, object]: ...


def _payload(result: object) -> JsonValue:
    if isinstance(result, BaseModel):
        dumped: JsonValue = result.model_dump(mode="json", by_alias=True, exclude_none=True)
        return dumped
    if result is None or isinstance(result, str | int | bool):
        return result
    if isinstance(result, list | dict):  # plain JSON from a custom client
        loaded: JsonValue = json.loads(json.dumps(result, default=repr))
        return loaded
    return repr(result)


def _is_error(payload: JsonValue) -> bool:
    return isinstance(payload, dict) and payload.get("isError") is True


class McpToolBridge:
    def __init__(
        self,
        session: ForkVaultSession,
        client: McpClient,
        *,
        server: str,
        timeout_seconds: float = 60.0,
    ) -> None:
        self._session = session
        self._client = client
        self._server = server
        self._timeout = timeout_seconds

    async def call_tool(
        self, name: str, arguments: dict[str, Any] | None = None
    ) -> StepResult[JsonValue]:
        """Await one MCP tool call as a ForkVault step (the step runs on a worker thread, the
        client keeps running on the caller's event loop)."""
        loop = asyncio.get_running_loop()
        return await asyncio.to_thread(self._step, loop, name, dict(arguments or {}))

    def _step(
        self, loop: asyncio.AbstractEventLoop, name: str, arguments: dict[str, Any]
    ) -> StepResult[JsonValue]:
        def call(ctx: ToolContext) -> JsonValue:
            future = asyncio.run_coroutine_threadsafe(self._client.call_tool(name, arguments), loop)
            try:
                payload = _payload(future.result(timeout=self._timeout))
            except TimeoutError:
                future.cancel()
                raise
            if _is_error(payload):
                ctx.mark_tool_error("mcp_error", f"{self._server}/{name} reported isError")
            return payload

        request = ActionRequest("tool.call", f"mcp:{self._server}/{name}", arguments, adapter="mcp")
        return self._session.vault.step(self._session.branch, request, call)


def _load_fastmcp() -> Any:
    try:
        module = importlib.import_module("mcp.server.fastmcp")
    except ImportError as exc:
        raise ConfigError(
            "the MCP adapter needs the optional extra: pip install 'forkvault[mcp]'"
        ) from exc
    return module.FastMCP


def _exposed(session: ForkVaultSession, tool: VaultTool[..., Any]) -> Callable[..., object]:
    """A ctx-less wrapper with the tool's public signature (what the MCP schema is built from)."""

    def handler(*args: Any, **kwargs: Any) -> object:
        return agent_result(tool.on(session, *args, **kwargs))

    signature = inspect.signature(tool.fn)
    ctx_name, *rest = signature.parameters
    params = [signature.parameters[p] for p in rest]
    handler.__signature__ = signature.replace(parameters=params)  # type: ignore[attr-defined]
    handler.__name__ = tool.name
    handler.__doc__ = tool.fn.__doc__
    annotations = dict(getattr(tool.fn, "__annotations__", {}))
    annotations.pop(ctx_name, None)
    handler.__annotations__ = annotations
    return handler


def serve_tools(
    session: ForkVaultSession, tools: Sequence[VaultTool[..., Any]], *, name: str = "forkvault"
) -> Any:
    """Build an MCP server (``FastMCP``) whose tools run as ForkVault steps. Call ``.run()`` on
    the result to serve it (stdio by default)."""
    server = _load_fastmcp()(name)
    for tool in tools:
        server.add_tool(_exposed(session, tool), name=tool.name, description=tool.fn.__doc__ or "")
    return server
