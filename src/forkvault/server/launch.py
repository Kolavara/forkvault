"""``forkvault serve``: wire a vault, the telemetry hub, and the app, then run uvicorn."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import uvicorn

from forkvault.core.errors import ForkVaultError
from forkvault.core.ids import SystemIdProvider
from forkvault.runtime import RuntimeOptions, open_vault
from forkvault.server.app import create_app, default_static_dir
from forkvault.server.deps import ServerState, origins_for, require_loopback
from forkvault.server.hub import TelemetryHub

TAIL_INTERVAL_SECONDS = 0.5


@dataclass(frozen=True)
class ServeOptions:
    project: Path
    host: str = "127.0.0.1"
    port: int = 8765
    branch: str = "main"
    token: str | None = None
    static_dir: Path | None = None


def build_state(opts: ServeOptions) -> ServerState:
    """Open the vault with the approval queue, so REST approvals reach waiting steps."""
    require_loopback(opts.host)
    hub = TelemetryHub()
    vault = open_vault(
        opts.project,
        sinks=[hub],
        options=RuntimeOptions(approval_queue=True, interactive=False),
    )
    hub.bind(vault.services.layout.runs, vault.run_id)
    try:
        vault.branch(opts.branch)  # the active branch must exist
    except ForkVaultError:
        vault.close()
        raise
    return ServerState(
        vault=vault,
        token=opts.token or SystemIdProvider().new_hex(16),
        hub=hub,
        allowed_origins=origins_for(opts.port),
        active_branch=opts.branch,
        static_dir=opts.static_dir or default_static_dir(),
    )


def cockpit_url(host: str, port: int, token: str) -> str:
    """Launch URL for the Cockpit. The token rides in the fragment, which browsers never send to
    the server (so it stays out of access logs); the app strips it from the address bar."""
    netloc = f"[{host}]" if ":" in host else host
    return f"http://{netloc}:{port}/#token={quote(token, safe='')}"


def run_server(state: ServerState, host: str, port: int) -> None:
    state.hub.start(TAIL_INTERVAL_SECONDS)
    try:
        uvicorn.run(create_app(state), host=host, port=port, log_level="warning")
    finally:
        state.hub.stop()
        state.vault.close()
