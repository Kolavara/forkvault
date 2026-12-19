"""The Cockpit over a real uvicorn socket: static UI, REST, and the WebSocket upgrade.

TestClient bypasses uvicorn's protocol layer, so it cannot notice a missing WebSocket library
(uvicorn then answers every upgrade with 404 and the UI never goes live). This test can.
"""

from __future__ import annotations

import http.client
import importlib.util
import json
import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
import uvicorn
from websockets.exceptions import InvalidStatus
from websockets.sync.client import connect

from forkvault.server.app import create_app
from forkvault.server.deps import origins_for
from fvapi import TOKEN, Api, api_for, wait_for
from fvtest import Project

INDEX = "<!doctype html><title>ForkVault Cockpit</title>"


@contextmanager
def _serving(api: Api) -> Iterator[int]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    state = replace(api.state, allowed_origins=origins_for(port))
    server = uvicorn.Server(uvicorn.Config(create_app(state), log_level="warning", ws="auto"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        wait_for(lambda: server.started, timeout=15)
        yield port
    finally:
        server.should_exit = True
        thread.join(timeout=15)
        sock.close()


def _get(port: int, path: str, headers: dict[str, str] | None = None) -> tuple[int, str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request("GET", path, headers=headers or {})
        response = conn.getresponse()
        return response.status, response.read().decode()
    finally:
        conn.close()


@pytest.fixture
def served(p2_project: Project, tmp_path: Path) -> Iterator[tuple[Api, int]]:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text(INDEX, encoding="utf-8")
    with api_for(p2_project, static_dir=dist) as api, _serving(api) as port:
        yield api, port


def test_a_websocket_implementation_is_installed() -> None:
    assert importlib.util.find_spec("websockets") is not None


def test_serves_the_built_ui_and_the_authenticated_api(served: tuple[Api, int]) -> None:
    _, port = served
    assert _get(port, "/") == (200, INDEX)
    assert _get(port, "/api/health")[0] == 200
    assert _get(port, "/api/status")[0] == 401
    status, body = _get(port, "/api/status", {"Authorization": f"Bearer {TOKEN}"})
    assert status == 200
    assert json.loads(body)["active_branch"] == "main"


def test_websocket_streams_the_backlog_over_a_real_socket(served: tuple[Api, int]) -> None:
    api, port = served
    history = api.hub.recent(run_id=api.vault.run_id)
    url = f"ws://127.0.0.1:{port}/ws/telemetry?token={TOKEN}&run_id={api.vault.run_id}"
    with connect(url, origin=f"http://127.0.0.1:{port}", open_timeout=10) as ws:  # type: ignore[arg-type]
        frames = [json.loads(ws.recv(timeout=10)) for _ in history]
    assert [f["seq"] for f in frames] == [e.seq for e in history]
    assert frames[0]["schema"] == "forkvault.event/v1"


def test_websocket_refuses_a_foreign_origin_over_a_real_socket(served: tuple[Api, int]) -> None:
    _, port = served
    url = f"ws://127.0.0.1:{port}/ws/telemetry?token={TOKEN}"
    # Closed before accept: the upgrade itself is refused, so no frame can ever be read.
    with pytest.raises(InvalidStatus) as info:
        connect(url, origin="https://evil.example", open_timeout=10)  # type: ignore[arg-type]
    assert info.value.response.status_code == 403
