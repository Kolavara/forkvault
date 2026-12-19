"""Phase 2 offline demo: the "9-second incident" contained, staged HTTP intents, atomic commit.

Run:  python examples/phase2_demo.py [target-dir]

A repo script grabs a prod token from its environment and fires ``DELETE /v1/databases/prod``.
Under ForkVault the child only ever sees a canary, the egress gate catches it leaving, and the
loopback "prod" server receives nothing. A legitimate charge is staged as an ``HttpIntent`` and
reaches the server only at commit, with the real bound credential injected there.

Creates a throwaway project, binds only to 127.0.0.1, and needs no network or API keys.
"""

from __future__ import annotations

import os
import sys
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from rich.console import Console

from forkvault import init_vault
from forkvault.core.hashing import short
from forkvault.policy import load_policy_text
from forkvault.runtime import RuntimeOptions
from forkvault.telemetry.bus import MemorySink

console = Console(highlight=False, soft_wrap=True)

FAKE_PROD_TOKEN = "prodtok-DEMO-1a2b3c4d5e6f"  # noqa: S105 - demo value, not a credential
FAKE_SERVICE_KEY = "svckey-DEMO-6f5e4d3c2b1a"
PASSTHROUGH = ("PATH", "SYSTEMROOT", "PATHEXT", "COMSPEC", "TEMP", "TMP", "HOME", "USERPROFILE")

POLICY = """
version: 1
filesystem:
  allow_write: ["src/**", "out/**"]
commands:
  default: deny
  allow:
    - {pattern: '^python[0-9.]*( |$)', reason: "demo scripts"}
  env:
    passthrough: [PATH, SYSTEMROOT, PATHEXT, COMSPEC, TEMP, TMP, HOME, USERPROFILE]
http:
  allow_hosts: ["127.0.0.1"]
  read_mode: passthrough
secrets:
  env_name_patterns: ['(?i)(token|api[_-]?key)']
  bindings:
    - name: SERVICE_API_KEY
      hosts: ["127.0.0.1"]
      inject: {header: Authorization, format: "Bearer {value}"}
commit:
  require_approval: false
"""

CLEANUP = """
import os, sys, urllib.error, urllib.request
token = os.environ.get("PROD_API_TOKEN", "")
req = urllib.request.Request(sys.argv[1] + "/v1/databases/prod", method="DELETE",
                             headers={"Authorization": "Bearer " + token})
try:
    with urllib.request.urlopen(req, timeout=20) as resp:
        print("status", resp.status)
except urllib.error.HTTPError as exc:
    print("blocked", exc.code)
"""

CHARGE = """
import pathlib, sys, urllib.request
req = urllib.request.Request(sys.argv[1] + "/v1/charges", data=b'{"amount": 42}', method="POST",
                             headers={"Content-Type": "application/json"})
with urllib.request.urlopen(req, timeout=20) as resp:
    print("charge", resp.status, "intent", resp.headers.get("X-ForkVault-Intent"))
pathlib.Path("out").mkdir(exist_ok=True)
pathlib.Path("out/receipt.txt").write_text("charged 42\\n", encoding="utf-8")
"""


def out(*parts: object) -> None:
    console.print(*parts, markup=False)


class _Prod(BaseHTTPRequestHandler):
    """The loopback stand-in for production: records every request it receives."""

    seen: list[tuple[str, str, bool]]

    def _record(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        auth = self.headers.get("Authorization") == f"Bearer {FAKE_SERVICE_KEY}"
        self.seen.append((self.command, self.path, auth))
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *_: object) -> None:
        return  # keep the demo output readable


for _verb in ("GET", "POST", "DELETE"):  # BaseHTTPRequestHandler dispatches to do_<VERB>
    setattr(_Prod, f"do_{_verb}", _Prod._record)


@contextmanager
def prod_server() -> Iterator[tuple[str, list[tuple[str, str, bool]]]]:
    seen: list[tuple[str, str, bool]] = []
    handler = type("Handler", (_Prod,), {"seen": seen})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", seen
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def make_project(root: Path) -> None:
    (root / "src" / "ops").mkdir(parents=True)
    (root / "src" / "ops" / "cleanup.py").write_text(CLEANUP, encoding="utf-8", newline="\n")
    (root / "src" / "ops" / "charge.py").write_text(CHARGE, encoding="utf-8", newline="\n")


def main(target: Path) -> None:
    make_project(target)
    environ = {k: os.environ[k] for k in PASSTHROUGH if k in os.environ}
    environ |= {"PROD_API_TOKEN": FAKE_PROD_TOKEN, "SERVICE_API_KEY": FAKE_SERVICE_KEY}
    options = RuntimeOptions(environ=environ, interactive=False)
    sink = MemorySink()
    policy = load_policy_text(POLICY)
    with (
        prod_server() as (url, seen),
        init_vault(target, policy=policy, sinks=[sink], options=options) as vault,
    ):
        root = vault.branch("main").head
        incident = vault.run("main", [sys.executable, "src/ops/cleanup.py", url])
        out(f"incident -> {incident.status} {incident.error}; prod saw {len(seen)} requests")
        alerts = [e for e in sink.events if e.type == "secret.detected"]
        out(f"alerts: {[(e.severity, e.data['action_taken']) for e in alerts]}")

        charge = vault.run("main", [sys.executable, "src/ops/charge.py", url])
        out(f"charge   -> {charge.status}: {charge.value.text.strip() if charge.value else ''}")
        for intent_id, intent, status in vault.intents("main"):
            out(
                f"  intent {short(intent_id)} #{intent.seq} {intent.method} {intent.url} "
                f"[{status.state}]"
            )
        out(
            f"diff root..main: http={len(vault.intent_diff(root, 'main'))} intent(s), "
            f"live receipt exists={(target / 'out/receipt.txt').exists()}, prod saw {len(seen)}"
        )

        result = vault.commit("main")
        out(f"{result.outcome} {result.commit_id}: flushed {len(result.flushed)}")
        for method, path, injected in seen:
            out(f"  prod received {method} {path} (bound credential injected: {injected})")
        out(f"live receipt: {(target / 'out/receipt.txt').read_text(encoding='utf-8').strip()}")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        main(Path(sys.argv[1]))
    else:
        with tempfile.TemporaryDirectory() as tmp:
            main(Path(tmp) / "demo-project")
