"""Cockpit API test harness: a Phase 2 vault behind the FastAPI app, offline (TestClient)."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi.testclient import TestClient

from forkvault.core.clock import SteppingClock
from forkvault.core.ids import SeededIdProvider
from forkvault.core.vault import Vault
from forkvault.runtime import RuntimeOptions, init_vault
from forkvault.server.app import create_app
from forkvault.server.deps import ServerState, origins_for
from forkvault.server.hub import TelemetryHub
from fvtest import Project, p2_environ

TOKEN = "test-token-0123456789abcdef"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@dataclass
class Api:
    client: TestClient
    vault: Vault
    hub: TelemetryHub
    state: ServerState


@contextmanager
def api_for(project: Project, *, static_dir: object = None) -> Iterator[Api]:
    hub = TelemetryHub()
    vault = init_vault(
        project.root,
        policy=project.policy,
        ids=SeededIdProvider("seed"),
        clock=SteppingClock(datetime(2026, 1, 1, tzinfo=UTC)),
        sinks=[project.sink, hub],
        options=RuntimeOptions(environ=p2_environ(), interactive=False, approval_queue=True),
    )
    hub.bind(vault.services.layout.runs, vault.run_id)
    state = ServerState(
        vault=vault,
        token=TOKEN,
        hub=hub,
        allowed_origins=origins_for(8765),
        static_dir=static_dir,  # type: ignore[arg-type]
    )
    try:
        with TestClient(create_app(state), headers=AUTH) as client:
            yield Api(client, vault, hub, state)
    finally:
        vault.close()


def wait_for[T](probe: Callable[[], T | None], timeout: float = 30.0) -> T:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = probe()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("condition not reached in time")
