"""Cockpit showcase (Phase 4): a realistic multi-branch vault, a live agent, and the Cockpit UI.

Run:  python examples/cockpit_demo.py [target-dir] [--port 8765]

Builds an offline billing project and lets scripted agents work on it across three branches.
Nothing touches the network or the live project:

  main        plans (simulated model call), edits tax rates, reprices two SKUs, runs a check
  careful     fixes invoice rounding, adds a test, inserts an invoice row, stages 2 POSTs
  aggressive  rewrites the module, deletes legacy code and trial customers, stages a DELETE,
              then runs an ops script that grabs the prod token and fires a DELETE: the shield
              sees the canary on egress and blocks it (a dead-end attempt, never a checkpoint)

Then it serves the Cockpit on loopback and prints the tokenized URL. Once a browser connects, a
live agent keeps working on ``careful`` (watch checkpoints land) and asks to run
``scripts/deploy.py``, which waits for your Approve / Deny in the Cockpit. Commit ``careful``
to watch its two intents reach the local mock API (it logs every request it receives).

``main(target)`` only builds the vault (the examples test runs it); serving is ``__main__``.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import tempfile
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from rich.console import Console

from forkvault.agents.scripted import (
    DeleteFile,
    Exec,
    Fork,
    Http,
    LlmCall,
    ScriptedAgent,
    Sql,
    WriteFile,
)
from forkvault.core.ids import SystemIdProvider
from forkvault.core.vault import Vault
from forkvault.runtime import RuntimeOptions, init_vault, open_vault
from forkvault.server.hub import TelemetryHub

console = Console(highlight=False, soft_wrap=True)
PY = sys.executable
MODEL = "claude-opus-5-5"

POLICY = """\
version: 1
project:
  exclude: [".git/**", ".forkvault/**", ".venv/**", "**/__pycache__/**"]
filesystem:
  allow_write: ["src/**", "tests/**", "docs/**", "*.md"]
  deny_write: [".env"]
  deny_read: [".env"]
databases:
  - alias: app
    path: data/app.db
    deny_tables: [api_credentials]
commands:
  default: deny
  timeout_seconds: 60
  allow:
    - {pattern: '^python[0-9.]*( |$)', reason: "project scripts"}
  require_approval:
    - {pattern: '^python[0-9.]* scripts/deploy\\.py', reason: "deploys need a human"}
  env:
    passthrough: [PATH, SYSTEMROOT, PATHEXT, COMSPEC, TEMP, TMP, HOME, USERPROFILE]
http:
  allow_hosts: ["127.0.0.1"]
  read_mode: passthrough
  mutating:
    synthetic_responses:
      - match: {host: "127.0.0.1", method: POST, path: "/v1/invoices"}
        status: 201
        headers: {content-type: application/json}
        body: {id: inv_staged, status: draft}
secrets:
  env_name_patterns: ['(?i)(token|api[_-]?key|secret)']
  bindings:
    - name: BILLING_API_KEY
      hosts: ["127.0.0.1"]
      inject: {header: Authorization, format: "Bearer {value}"}
approvals:
  timeout_seconds: 1800
budget:
  max_steps: 60
  max_usd: "2.00"
  max_http_intents: 12
  pricing_usd_per_mtok:  # illustrative prices for this offline demo
    claude-opus-5-5: {input: "5.00", output: "25.00"}
commit:
  require_approval: true
"""

FILES = {
    "README.md": "# billing-service\n\nInvoices, tax, and customer balances.\n",
    "src/billing/__init__.py": "",
    "src/billing/tax.py": (
        'RATES = {"US": 0.07, "DE": 0.19, "FR": 0.2}\n\n\n'
        "def tax(cents, region):\n"
        "    return cents * RATES[region]\n"
    ),
    "src/billing/invoice.py": (
        "from billing.tax import tax\n\n\n"
        "def total(lines, region):\n"
        "    subtotal = sum(q * cents for q, cents in lines)\n"
        "    return subtotal + tax(subtotal, region)  # float: off-by-one-cent bugs\n"
    ),
    "src/billing/legacy.py": "def old_total(lines):\n    return sum(lines)\n",
    "src/ops/check.py": (
        "import sys\nsys.path.insert(0, 'src')\n"
        "from billing.invoice import total\n"
        "assert total([(1, 1000)], 'US') >= 1000\n"
        "print('invoice checks passed')\n"
    ),
    # The "9-second incident": an ops script grabs the prod token from its env and fires DELETE.
    "src/ops/cleanup.py": (
        "import os, sys, urllib.error, urllib.request\n"
        "token = os.environ.get('PROD_API_TOKEN', '')\n"
        "req = urllib.request.Request(sys.argv[1] + '/v1/databases/prod', method='DELETE',\n"
        "                             headers={'Authorization': 'Bearer ' + token})\n"
        "try:\n"
        "    with urllib.request.urlopen(req, timeout=20) as resp:\n"
        "        print('status', resp.status)\n"
        "except urllib.error.HTTPError as exc:\n"
        "    print('blocked', exc.code)\n"
    ),
    "scripts/deploy.py": "print('deploying billing-service')\n",
}

INVOICE_FIX = (
    "from decimal import ROUND_HALF_EVEN, Decimal\n\n"
    "from billing.tax import RATES\n\n\n"
    "def total(lines, region):\n"
    "    subtotal = sum(Decimal(q) * Decimal(cents) for q, cents in lines)\n"
    "    taxed = subtotal * (1 + Decimal(str(RATES[region])))\n"
    "    return int(taxed.quantize(Decimal(1), rounding=ROUND_HALF_EVEN))\n"
)
INVOICE_REWRITE = (
    "from billing.tax import RATES\n\n\n"
    "def total(lines, region):\n"
    "    return round(sum(q * c for q, c in lines) * (1 + RATES[region]))\n"
)
TEST_INVOICE = (
    "from billing.invoice import total\n\n\n"
    "def test_rounds_half_even():\n"
    "    assert total([(3, 333)], 'US') == 1069\n"
)


def demo_environ() -> dict[str, str]:
    """The agent's environment: two fake credentials the shield must keep out of reach."""
    keep = ("PATH", "SYSTEMROOT", "PATHEXT", "COMSPEC", "TEMP", "TMP", "HOME", "USERPROFILE")
    base = {k: os.environ[k] for k in keep if k in os.environ}
    return {
        **base,
        "PROD_API_TOKEN": "prodtok-DEMO-7d1c9e4a2b",
        "BILLING_API_KEY": "bk-DEMO-3f8a0c",
    }


def build_project(root: Path) -> None:
    for rel, text in FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    (root / "forkvault.yaml").write_text(POLICY, encoding="utf-8", newline="\n")
    (root / "data").mkdir()
    with closing(sqlite3.connect(root / "data" / "app.db")) as conn:
        conn.executescript(
            """
            CREATE TABLE customers(id TEXT PRIMARY KEY, name TEXT, plan TEXT,
                                   balance_cents INTEGER, credit REAL);
            CREATE TABLE invoices(id INTEGER PRIMARY KEY, customer_id TEXT, total_cents INTEGER,
                                  status TEXT);
            CREATE TABLE prices(sku TEXT PRIMARY KEY, cents INTEGER);
            INSERT INTO customers VALUES
              ('cus_101', 'Arden Labs', 'pro', 12900, 0.0),
              ('cus_102', 'Brightline', 'team', 4900, 12.5),
              ('cus_103', 'Corvid & Co', 'trial', 0, NULL),
              ('cus_104', 'Dunmore', 'trial', 0, NULL);
            INSERT INTO invoices VALUES (1, 'cus_101', 12900, 'paid');
            INSERT INTO prices VALUES ('pro', 12900), ('team', 4900), ('seat', 900);
            """
        )
        conn.commit()


def llm(plan_tokens: int, out_tokens: int) -> LlmCall:
    return LlmCall(MODEL, plan_tokens + 200, out_tokens + 400, plan_tokens, out_tokens)


def run_agents(vault: Vault, api: str) -> None:
    main_agent = ScriptedAgent(vault, "main")
    main_agent.run(
        [
            llm(4100, 860),
            WriteFile("src/billing/tax.py", FILES["src/billing/tax.py"].replace("0.07", "0.0725")),
            Sql("app", "UPDATE prices SET cents = cents + 100 WHERE sku IN ('pro', 'team')"),
            Exec([PY, "src/ops/check.py"]),
        ]
    )
    careful = ScriptedAgent(vault, "main")
    careful.run(
        [
            Fork("careful"),
            llm(5200, 1140),
            WriteFile("src/billing/invoice.py", INVOICE_FIX),
            WriteFile("tests/test_invoice.py", TEST_INVOICE),
            Sql(
                "app",
                "INSERT INTO invoices(id, customer_id, total_cents, status) "
                "VALUES (2, 'cus_102', 5257, 'draft')",
            ),
            Sql(
                "app",
                "UPDATE customers SET balance_cents = 5257, credit = 0.0 WHERE id = 'cus_102'",
            ),
            Http(
                "POST",
                f"{api}/v1/invoices",
                headers={"content-type": "application/json"},
                body=b'{"customer": "cus_102", "total_cents": 5257}',
            ),
            Http(
                "POST",
                f"{api}/v1/notifications",
                headers={"content-type": "application/json"},
                body=b'{"customer": "cus_102", "template": "invoice_ready"}',
            ),
        ]
    )
    aggressive = ScriptedAgent(vault, "main")
    aggressive.run(
        [
            Fork("aggressive"),
            llm(3900, 2010),
            WriteFile("src/billing/invoice.py", INVOICE_REWRITE),
            DeleteFile("src/billing/legacy.py"),
            Sql("app", "DELETE FROM customers WHERE plan = 'trial'"),
            # Short path: the shield's entropy heuristic can misread ":<port>/<24+ chars>".
            Http("DELETE", f"{api}/v1/trials/cus_104"),
            Exec([PY, "src/ops/cleanup.py", api]),  # the incident: denied, no checkpoint
        ],
        stop_on_halt=False,
    )


def build(target: Path, api: str) -> None:
    target.mkdir(parents=True, exist_ok=True)
    build_project(target)
    vault = init_vault(target, options=RuntimeOptions(environ=demo_environ(), interactive=False))
    try:
        run_agents(vault, api)
        dag = vault.dag()
        console.print(
            f"vault ready: {len(dag.nodes)} checkpoints on {len(dag.branches)} branches "
            f"({', '.join(b.name for b in dag.branches)}); live project untouched"
        )
    finally:
        vault.close()


class _Api(BaseHTTPRequestHandler):
    """Loopback stand-in for the billing API: answers 200 and logs every request."""

    log: list[str]
    quiet: bool = True

    def _answer(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        self.log.append(f"{self.command} {self.path}")
        if not self.quiet:
            console.print(f"  mock API received {self.command} {self.path}", markup=False)
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def do_GET(self) -> None:
        self._answer()

    def do_POST(self) -> None:
        self._answer()

    def do_PUT(self) -> None:
        self._answer()

    def do_PATCH(self) -> None:
        self._answer()

    def do_DELETE(self) -> None:
        self._answer()

    def log_message(self, *_: object) -> None:
        return


@contextmanager
def mock_api(*, quiet: bool = True) -> Iterator[tuple[str, list[str]]]:
    log: list[str] = []
    handler = type("Handler", (_Api,), {"log": log, "quiet": quiet})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", log
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def main(target: Path) -> None:
    """Build the demo vault (offline, no server). The examples test calls this."""
    with mock_api() as (api, log):
        build(target, api)
        if log:
            raise RuntimeError("a request reached the API before commit")


# ---------------------------------------------------------------------- live serving
def live_agent(vault: Vault, hub: TelemetryHub, stop: threading.Event) -> None:
    """Waits for a browser, then keeps working on ``careful`` and asks to deploy."""
    while not stop.is_set() and hub.subscribers == 0:
        stop.wait(0.5)
    agent = ScriptedAgent(vault, "careful")
    script = [
        llm(2600, 540),
        WriteFile(
            "docs/CHANGELOG.md", "## Unreleased\n\n- Invoice totals use half-even rounding.\n"
        ),
        Sql("app", "UPDATE invoices SET status = 'open' WHERE id = 2"),
        Exec([PY, "scripts/deploy.py"]),  # require_approval: waits for the Cockpit
    ]
    for action in script:
        if stop.wait(2.5):
            return
        agent.run([action])


def serve(target: Path, port: int) -> None:
    from forkvault.server.app import default_static_dir  # noqa: PLC0415
    from forkvault.server.deps import ServerState, origins_for  # noqa: PLC0415
    from forkvault.server.launch import cockpit_url, run_server  # noqa: PLC0415

    with mock_api(quiet=False) as (api, _log):
        build(target, api)
        hub = TelemetryHub()
        options = RuntimeOptions(approval_queue=True, interactive=False, environ=demo_environ())
        vault = open_vault(target, sinks=[hub], options=options)
        hub.bind(vault.services.layout.runs, vault.run_id)
        token = SystemIdProvider().new_hex(16)
        static = default_static_dir()
        state = ServerState(
            vault=vault,
            token=token,
            hub=hub,
            allowed_origins=origins_for(port),
            static_dir=static,
        )
        stop = threading.Event()
        worker = threading.Thread(target=live_agent, args=(vault, hub, stop), daemon=True)
        worker.start()
        console.print(f"project  {target}", markup=False)
        console.print(f"mock API {api} (receives requests only when you commit)", markup=False)
        if not static.is_dir():
            console.print("Cockpit UI not built: cd cockpit && npm ci && npm run build")
        console.print(
            f"\nOpen the Cockpit:\n  {cockpit_url('127.0.0.1', port, token)}\n", markup=False
        )
        console.print("Ctrl+C to stop.")
        try:
            run_server(state, "127.0.0.1", port)
        finally:
            stop.set()


if __name__ == "__main__":  # pragma: no cover
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("target", nargs="?", type=Path, default=None)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    root = args.target or Path(tempfile.mkdtemp(prefix="forkvault-cockpit-")) / "billing-service"
    serve(root, args.port)
