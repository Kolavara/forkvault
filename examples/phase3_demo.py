"""Phase 3 offline demo: parallel time travel, cross-branch compare, the SDK, and the DAG index.

Run:  python examples/phase3_demo.py [target-dir]

Three agents start from the same checkpoint and work concurrently on overlapping files, the same
SQLite row, and the same HTTP endpoint. Each lands on its own branch; nothing leaks between them,
the live project stays untouched, and the HTTP calls are only *staged*. A human compares the
branches, commits the winner, and that commit is the only live mutation. No network, no API keys.
"""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import threading
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from rich.console import Console

from forkvault.adapters import ForkVaultSession, ToolContext, agent_result, vault_tool
from forkvault.core.hashing import short
from forkvault.policy import load_policy_text

console = Console(highlight=False, soft_wrap=True)

POLICY = """
version: 1
filesystem:
  allow_write: ["src/**"]
databases:
  - alias: app
    path: data/app.db
http:
  allow_hosts: ["127.0.0.1"]
commit:
  require_approval: false
"""

STRATEGIES = {
    "careful": ("def price(x):\n    return round(x * 1.05, 2)\n", 105),
    "bold": ("def price(x):\n    return x * 2\n", 200),
    "lazy": ("def price(x):\n    return x\n", 100),
}


@vault_tool
def rewrite(ctx: ToolContext, text: str) -> int:
    """Rewrite the pricing module in the branch workspace."""
    ctx.write_text("src/pricing.py", text)
    return len(text)


@vault_tool
def set_price(ctx: ToolContext, cents: int) -> int:
    return (
        ctx.db("app").execute("UPDATE prices SET cents = ? WHERE sku = 'demo'", (cents,)).rowcount
    )


class _Api(BaseHTTPRequestHandler):
    """Loopback stand-in for the production pricing API: records every request."""

    seen: list[tuple[str, bytes]]

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.seen.append((self.path, body))
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *_: object) -> None:
        return


@contextmanager
def pricing_api() -> Iterator[tuple[str, list[tuple[str, bytes]]]]:
    seen: list[tuple[str, bytes]] = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), type("Handler", (_Api,), {"seen": seen}))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", seen
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def check(ok: bool, message: str) -> None:
    if not ok:
        raise RuntimeError(message)


def build_project(root: Path) -> None:
    (root / "src").mkdir(parents=True)
    (root / "src" / "pricing.py").write_text("def price(x):\n    return x\n", encoding="utf-8")
    (root / "data").mkdir()
    with closing(sqlite3.connect(root / "data" / "app.db")) as conn:
        conn.execute("CREATE TABLE prices(sku TEXT PRIMARY KEY, cents INTEGER)")
        conn.execute("INSERT INTO prices VALUES ('demo', 100)")
        conn.commit()


def make_agent(api: str) -> Callable[[ForkVaultSession], str]:
    def agent(session: ForkVaultSession) -> str:
        """One branch's agent: three transactional steps (file, row, staged HTTP)."""
        text, cents = STRATEGIES[session.branch]
        rewrite(text)
        set_price(cents)
        body = f'{{"sku": "demo", "cents": {cents}}}'.encode()
        staged = session.http("POST", f"{api}/v1/prices", body=body)
        value = agent_result(staged)["value"]
        status = value["status"] if isinstance(value, dict) else value
        console.print(f"  [{session.branch}] POST staged, agent saw HTTP {status}", markup=False)
        return session.head

    return agent


def main(target: Path) -> None:
    build_project(target)
    policy = load_policy_text(POLICY)
    with pricing_api() as (api, seen), ForkVaultSession.open(target, policy=policy) as session:
        console.print(f"baseline {short(session.head)}; forking 3 branches from it")
        session.fork_many(list(STRATEGIES))
        heads = session.parallel(dict.fromkeys(STRATEGIES, make_agent(api)))
        for name, head in heads.items():
            console.print(f"  {name:<8} head {short(head)}")

        diff = session.vault.compare("careful", "bold")
        console.print(
            f"compare careful -> bold: files {[d.path for d in diff.files]}, "
            f"db rows {len(diff.db)}, http -{len(diff.http_only_in_from)} "
            f"+{len(diff.http_only_in_to)}"
        )
        dag = session.vault.dag()
        console.print(
            f"DAG: {len(dag.nodes)} nodes, {len(dag.edges)} edges, {len(dag.branches)} branches"
        )
        live = (target / "src" / "pricing.py").read_text(encoding="utf-8")
        check(live == "def price(x):\n    return x\n", "live world changed before commit")
        check(seen == [], "a request reached the API before commit")
        console.print("live project untouched; API received 0 requests")

        result = session.checkout("careful").commit(approved=True)
        check(len(seen) == 1, "expected exactly one flushed request")
        check(b'"cents": 105' in seen[0][1], "the winning branch's intent was not flushed")
        console.print(f"{result.outcome} careful: API received {len(seen)} request (the winner)")


if __name__ == "__main__":  # pragma: no cover
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp()) / "demo")
