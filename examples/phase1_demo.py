"""Phase 1 offline demo: steps, a denial, fork, rollback, diff, and an atomic FS + DB commit.

Run:  python examples/phase1_demo.py [target-dir]

Creates a throwaway project (default: a fresh temporary directory), never touches anything else,
and needs no network or API keys.
"""

from __future__ import annotations

import contextlib
import sqlite3
import sys
import tempfile
from pathlib import Path

from rich.console import Console

from forkvault import ActionRequest, ToolContext, init_vault
from forkvault.core.hashing import short
from forkvault.fs.diff import unified_diff
from forkvault.policy import load_policy_text

console = Console(highlight=False, soft_wrap=True)


def out(*parts: object, end: str = "\n") -> None:
    console.print(*parts, end=end, markup=False)


POLICY = """
version: 1
filesystem:
  allow_write: ["src/**"]
  deny_write: ["src/secrets/**"]
databases:
  - alias: app
    path: data/app.db
    readonly_tables: [audit_log]
commit:
  require_approval: false
"""


def make_project(root: Path) -> None:
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("print('v1')\n", encoding="utf-8", newline="\n")
    (root / "data").mkdir()
    with contextlib.closing(sqlite3.connect(root / "data" / "app.db")) as conn:
        conn.executescript(
            "CREATE TABLE todos(id INTEGER PRIMARY KEY, title TEXT, done INTEGER);"
            "CREATE TABLE audit_log(id INTEGER PRIMARY KEY, msg TEXT);"
            "INSERT INTO todos VALUES (1, 'write docs', 0);"
        )
        conn.commit()


def edit(ctx: ToolContext) -> None:
    ctx.write_text("src/app.py", "print('v2')\n")
    ctx.db("app").execute("UPDATE todos SET done = 1 WHERE id = 1")
    ctx.db("app").execute("INSERT INTO todos (title, done) VALUES ('ship phase 1', 0)")


def main(target: Path) -> None:
    make_project(target)
    vault = init_vault(target, policy=load_policy_text(POLICY))
    root = vault.branch("main").head
    out(f"baseline {short(root)}")

    ok = vault.step("main", ActionRequest("tool.call", "edit"), edit)
    out(f"step edit      -> {ok.status} node {short(ok.node_id or '')}")
    denied = vault.step(
        "main",
        ActionRequest("tool.call", "leak"),
        lambda ctx: ctx.write_text("src/secrets/key.txt", "nope"),
    )
    out(f"step leak      -> {denied.status} {denied.error}")
    tampered = vault.step(
        "main",
        ActionRequest("tool.call", "tamper"),
        lambda ctx: ctx.db("app").execute("DELETE FROM audit_log"),
    )
    out(f"step tamper    -> {tampered.status} {tampered.error}")

    vault.fork("experiment")
    vault.step(
        "experiment",
        ActionRequest("tool.call", "wild"),
        lambda ctx: ctx.write_text("src/app.py", "print('wild idea')\n"),
    )
    out("experiment app.py:", (vault.workspace("experiment") / "src/app.py").read_text().strip())
    vault.rollback("experiment", ok.node_id or "")
    out("after rollback  :", (vault.workspace("experiment") / "src/app.py").read_text().strip())

    out("diff baseline..main:")
    sets = vault.diff(root, "main")
    for delta in sets["fs"].fs:
        out(unified_diff(vault.services.store, delta), end="")
    for row in sets["db"].db:
        out(f"  db {row.op} {row.table} {row.pk}")

    out("live app.py before commit:", (target / "src/app.py").read_text().strip())
    result = vault.commit("main")
    out(f"{result.outcome} {result.commit_id}")
    out("live app.py after commit :", (target / "src/app.py").read_text().strip())
    with contextlib.closing(sqlite3.connect(target / "data" / "app.db")) as conn:
        out("live todos:", conn.execute("SELECT * FROM todos ORDER BY id").fetchall())


if __name__ == "__main__":
    if len(sys.argv) > 1:
        main(Path(sys.argv[1]))
    else:
        with tempfile.TemporaryDirectory() as tmp:
            main(Path(tmp) / "demo-project")
