"""Test helpers shared by unit and integration tests (importable via ``pythonpath``)."""

from __future__ import annotations

import contextlib
import hashlib
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from forkvault.core.clock import SteppingClock
from forkvault.core.ids import SeededIdProvider
from forkvault.core.vault import Vault
from forkvault.policy import LoadedPolicy, load_policy_text
from forkvault.runtime import init_vault, open_vault
from forkvault.telemetry.bus import MemorySink

FIXTURE_SECRET = "sk-ant-TEST-FIXTURE-SECRETVALUE"

BASE_POLICY = """
version: 1
filesystem:
  allow_write: ["src/**", "docs/**", "vendor/**", "*.md"]
  deny_write: ["src/locked/**", ".env"]
  deny_read: [".env"]
  readonly: ["vendor/**"]
  max_file_bytes: 4096
databases:
  - alias: app
    path: data/app.db
    deny_tables: [api_credentials]
    readonly_tables: [audit_log]
    max_rows_changed_per_step: 5
commit:
  require_approval: false
"""

SCHEMA = """
CREATE TABLE users(id INTEGER PRIMARY KEY, name TEXT NOT NULL, score REAL, avatar BLOB);
CREATE TABLE tags(name TEXT PRIMARY KEY, weight INTEGER) WITHOUT ROWID;
CREATE TABLE notes(body TEXT);
CREATE TABLE audit_log(id INTEGER PRIMARY KEY, msg TEXT);
CREATE TABLE api_credentials(service TEXT, token TEXT);
CREATE INDEX users_name ON users(name);
INSERT INTO users VALUES (1, 'ann', 1.5, x'00ff10'), (2, 'bob', NULL, NULL);
INSERT INTO tags VALUES ('red', 1), ('blue', 2);
INSERT INTO notes VALUES ('first'), ('second');
INSERT INTO audit_log VALUES (1, 'created');
"""


def make_db(path: Path, script: str = SCHEMA) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.executescript(script)
        conn.commit()


def query(path: Path, sql: str) -> list[tuple[object, ...]]:
    with contextlib.closing(sqlite3.connect(path)) as conn:
        return conn.execute(sql).fetchall()


def tree_hashes(root: Path, skip: str = ".forkvault") -> dict[str, str]:
    """Byte-level hash of every file under ``root`` (live-world guard)."""
    out: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if rel == skip or rel.startswith(skip + "/") or not path.is_file():
            continue
        out[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


@dataclass
class Project:
    root: Path
    policy: LoadedPolicy
    sink: MemorySink

    @property
    def db_path(self) -> Path:
        return self.root / "data" / "app.db"

    def vault(self, seed: str = "seed") -> Vault:
        return open_vault(
            self.root,
            policy=self.policy,
            ids=SeededIdProvider(seed + "-reopen"),
            clock=SteppingClock(datetime(2026, 1, 1, tzinfo=UTC)),
            sinks=[self.sink],
        )


def build_project(root: Path, policy_text: str = BASE_POLICY, *, with_db: bool = True) -> Project:
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("print('hello')\n", encoding="utf-8", newline="\n")
    (root / "src" / "util.py").write_text("X = 1\n", encoding="utf-8", newline="\n")
    (root / "docs").mkdir()
    (root / "docs" / "guide.md").write_text("# Guide\n", encoding="utf-8", newline="\n")
    (root / "vendor").mkdir()
    (root / "vendor" / "lib.txt").write_text("third party\n", encoding="utf-8", newline="\n")
    (root / "README.md").write_text("readme\n", encoding="utf-8", newline="\n")
    (root / ".env").write_text(
        f"ANTHROPIC_API_KEY={FIXTURE_SECRET}\n", encoding="utf-8", newline="\n"
    )
    if with_db:
        make_db(root / "data" / "app.db")
    return Project(root, load_policy_text(policy_text), MemorySink())


def new_vault(project: Project, seed: str = "seed") -> Vault:
    return init_vault(
        project.root,
        policy=project.policy,
        ids=SeededIdProvider(seed),
        clock=SteppingClock(datetime(2026, 1, 1, tzinfo=UTC)),
        sinks=[project.sink],
    )
