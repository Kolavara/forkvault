"""Loopback staging proxy for subprocesses (ARCHITECTURE §6.3).

One asyncio server per vault, on ``127.0.0.1:<ephemeral>``, started lazily on a daemon thread.
Each spawned process gets a per-spawn routing token that maps its traffic to its step scope:

* forward-proxy mode: ``HTTP_PROXY=http://fv:<token>@127.0.0.1:<port>`` (the client sends the
  token as ``Proxy-Authorization``; anything without a live token gets ``407``);
* base-URL mode: ``<VAR>=http://127.0.0.1:<port>/__fv/<token>/<scheme>/<host>/<path>`` for
  clients that speak plain HTTP to a configurable base URL (the gate sees the real upstream URL);
* ``CONNECT host:port``: host-gated opaque tunnel (``http.opaque_tunnel_hosts`` only).

Every request is decided by :class:`EgressGate` on a worker thread; the proxy itself never
decides and never sends a mutation upstream.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Final
from urllib.parse import urlsplit

from forkvault.core.errors import EgressError, PolicyDeniedError
from forkvault.core.exchange import HttpReply, HttpRequestSpec
from forkvault.core.ids import IdProvider
from forkvault.core.surface import StepScope
from forkvault.egress.gate import EgressGate, error_reply
from forkvault.egress.wire import MAX_HEAD, RequestHead, WireError, read_body, read_head, render

REVERSE_PREFIX: Final = "/__fv/"
_PIPE_CHUNK: Final = 64 * 1024
_START_TIMEOUT: Final = 10.0


@dataclass(frozen=True)
class ProxyEndpoint:
    host: str
    port: int
    token: str

    @property
    def proxy_url(self) -> str:
        return f"http://fv:{self.token}@{self.host}:{self.port}"

    def base_url(self, upstream: str) -> str:
        """Base-URL rewrite for ``upstream`` (e.g. ``https://api.example.com/v1``)."""
        scheme, _, rest = upstream.partition("://")
        if scheme not in ("http", "https") or not rest:
            raise EgressError("base URL must be absolute http(s)", code="FV-HTTP-001")
        return f"http://{self.host}:{self.port}{REVERSE_PREFIX}{self.token}/{scheme}/{rest}"


def _token_from_auth(head: RequestHead) -> str | None:
    value = head.header("proxy-authorization") or ""
    scheme, _, encoded = value.partition(" ")
    if scheme.lower() != "basic":
        return None
    try:
        user, _, password = base64.b64decode(encoded, validate=True).decode().partition(":")
    except (binascii.Error, UnicodeDecodeError):
        return None
    return password if user == "fv" else None


class EgressProxy:
    def __init__(self, gate: EgressGate, ids: IdProvider, *, bind: str, port: int) -> None:
        self._gate = gate
        self._ids = ids
        self._bind = "127.0.0.1" if bind == "localhost" else bind
        self._port = port
        self._routes: dict[str, StepScope] = {}
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ready = threading.Event()
        self._bound_port = 0
        self._tasks: set[asyncio.Task[None]] = set()

    # ------------------------------------------------------------------ lifecycle
    @contextlib.contextmanager
    def serving(self, scope: StepScope) -> Iterator[ProxyEndpoint]:
        """Route a fresh token to ``scope`` for the duration of one spawn."""
        self._ensure_started()
        token = self._ids.new_hex(16)
        with self._lock:
            self._routes[token] = scope
        try:
            yield ProxyEndpoint(self._bind, self._bound_port, token)
        finally:
            with self._lock:
                self._routes.pop(token, None)

    def _ensure_started(self) -> None:
        with self._lock:
            if self._thread is not None:
                return
            loop = asyncio.new_event_loop()
            self._loop = loop
            self._thread = threading.Thread(
                target=self._run, args=(loop,), name="fv-egress-proxy", daemon=True
            )
            self._thread.start()
        if not self._ready.wait(_START_TIMEOUT) or self._bound_port == 0:
            raise EgressError("egress proxy failed to start", code="FV-HTTP-007")

    def _run(self, loop: asyncio.AbstractEventLoop) -> None:
        asyncio.set_event_loop(loop)
        server = loop.run_until_complete(
            asyncio.start_server(self._client, self._bind, self._port, limit=MAX_HEAD)
        )
        self._bound_port = int(server.sockets[0].getsockname()[1])
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            server.close()
            loop.run_until_complete(server.wait_closed())
            for task in list(self._tasks):
                task.cancel()
            loop.run_until_complete(asyncio.gather(*self._tasks, return_exceptions=True))
            loop.run_until_complete(loop.shutdown_default_executor())
            loop.close()

    def close(self) -> None:
        with self._lock:
            loop, thread = self._loop, self._thread
            self._loop, self._thread = None, None
        if loop is None or thread is None:
            return
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=_START_TIMEOUT)

    # ------------------------------------------------------------------ connections
    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        try:
            # A client that disconnects mid-request gets nothing decided or sent on its behalf.
            with contextlib.suppress(ConnectionError, asyncio.IncompleteReadError):
                await self._serve(reader, writer)
        finally:
            writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await writer.wait_closed()
            if task is not None:
                self._tasks.discard(task)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await read_head(reader)
            if head.method == "CONNECT":
                await self._connect(head, reader, writer)
                return
            body = await read_body(reader, head)
        except WireError as exc:
            status = 413 if exc.code == "FV-HTTP-002" else 400
            writer.write(render(error_reply(status, exc)))
            await writer.drain()
            return
        routed = self._route(head, body)
        if isinstance(routed, HttpReply):
            reply = routed
        else:
            scope, spec = routed
            loop = asyncio.get_running_loop()
            reply = await loop.run_in_executor(None, self._gate.handle, scope, spec)
        writer.write(render(reply))
        await writer.drain()

    def _scope_for(self, token: str | None) -> StepScope | None:
        with self._lock:
            return self._routes.get(token or "")

    def _self_target(self, target: str) -> str:
        """A base-URL request that reached us in absolute form (the client also honours
        ``HTTP_PROXY``) is unwrapped to its origin-form reverse path."""
        split = urlsplit(target)
        own = split.hostname == self._bind and split.port == self._bound_port
        if own and split.path.startswith(REVERSE_PREFIX):
            return split.path + (f"?{split.query}" if split.query else "")
        return target

    def _route(
        self, head: RequestHead, body: bytes
    ) -> tuple[StepScope, HttpRequestSpec] | HttpReply:
        target = self._self_target(head.target)
        if target.startswith(REVERSE_PREFIX):
            token, _, rest = target[len(REVERSE_PREFIX) :].partition("/")
            scheme, _, remainder = rest.partition("/")
            url = f"{scheme}://{remainder}"
            scope = self._scope_for(token) if scheme in ("http", "https") else None
        elif target.lower().startswith(("http://", "https://")):
            url = target
            scope = self._scope_for(_token_from_auth(head))
        else:
            return error_reply(400, WireError("unsupported request target"))
        if scope is None:
            denied = PolicyDeniedError("unknown proxy token", context={"rule_id": "builtin.proxy"})
            reply = error_reply(407, denied)
            return HttpReply(407, (*reply.headers, ("proxy-authenticate", "Basic")), reply.body)
        return scope, HttpRequestSpec(head.method, url, head.headers, body)

    async def _connect(
        self, head: RequestHead, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        scope = self._scope_for(_token_from_auth(head))
        host, _, port_text = head.target.rpartition(":")
        if scope is None or not host or not port_text.isdigit():
            writer.write(render(error_reply(407, WireError("unknown proxy token"))))
            await writer.drain()
            return
        loop = asyncio.get_running_loop()
        try:
            await loop.run_in_executor(None, self._gate.tunnel, scope, host.strip("[]"))
        except PolicyDeniedError as exc:
            writer.write(render(error_reply(403, exc)))
            await writer.drain()
            return
        up_reader, up_writer = await asyncio.open_connection(host.strip("[]"), int(port_text))
        writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        await writer.drain()
        try:
            await asyncio.gather(_pipe(reader, up_writer), _pipe(up_reader, writer))
        finally:
            up_writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await up_writer.wait_closed()


async def _pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
    try:
        while chunk := await src.read(_PIPE_CHUNK):
            dst.write(chunk)
            await dst.drain()
    finally:
        with contextlib.suppress(OSError, RuntimeError):
            if dst.can_write_eof():
                dst.write_eof()
