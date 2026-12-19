"""``DbAdapter`` protocol (ARCHITECTURE §6.2) and its SQLite implementation.

The protocol is deliberately engine-neutral: a branch database is an opaque connection handle,
snapshots are logical ``DbManifest`` objects, and live apply returns a prepared transaction that
is finalized or aborted by the commit coordinator. Postgres (Phase 5) implements the same shape.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Protocol, TypeVar

from forkvault.core.cas import ObjectStore
from forkvault.core.models import DbDelta, DbManifest
from forkvault.db import sqlite_apply
from forkvault.db.authorizer import StepAuthorizer
from forkvault.db.sqlite_diff import diff_manifests
from forkvault.db.sqlite_snapshot import restore, snapshot, snapshot_file
from forkvault.policy.engine import PolicyEngine

C = TypeVar("C")
P = TypeVar("P")


class DbAdapter(Protocol[C, P]):
    def snapshot_live(self, location: Path) -> DbManifest: ...

    def open_branch(self, dest: Path, manifest: DbManifest) -> None: ...

    def connect_step(self, dest: Path, authorizer: StepAuthorizer, savepoint: str) -> C: ...

    def rollback_to(self, conn: C, savepoint: str) -> None: ...

    def release(self, conn: C, savepoint: str) -> None: ...

    def digest(self, conn: C) -> DbManifest: ...

    def diff(self, alias: str, a: DbManifest, b: DbManifest) -> list[DbDelta]: ...

    def apply(self, plan: sqlite_apply.ApplyPlan) -> P: ...

    def commit(self, prepared: P) -> None: ...

    def rollback(self, prepared: P) -> None: ...


class SqliteAdapter:
    """``DbAdapter[sqlite3.Connection, LiveTxn]``."""

    def __init__(self, store: ObjectStore, engine: PolicyEngine) -> None:
        self._store = store
        self._engine = engine

    def snapshot_live(self, location: Path) -> DbManifest:
        return snapshot_file(location, self._store)

    def snapshot_hash_only(self, location: Path) -> DbManifest:
        return snapshot_file(location, None)

    def open_branch(self, dest: Path, manifest: DbManifest) -> None:
        restore(dest, manifest, self._store)

    def connect_step(
        self, dest: Path, authorizer: StepAuthorizer, savepoint: str
    ) -> sqlite3.Connection:
        dest.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(dest, isolation_level=None, check_same_thread=False)
        try:
            conn.set_authorizer(authorizer)
            with authorizer.bypass():
                conn.execute(f"SAVEPOINT {savepoint}")
        except BaseException:
            conn.close()
            raise
        return conn

    def rollback_to(self, conn: sqlite3.Connection, savepoint: str) -> None:
        conn.execute(f"ROLLBACK TO {savepoint}")
        conn.execute(f"RELEASE {savepoint}")

    def release(self, conn: sqlite3.Connection, savepoint: str) -> None:
        conn.execute(f"RELEASE {savepoint}")

    def digest(self, conn: sqlite3.Connection) -> DbManifest:
        return snapshot(conn, self._store)

    def diff(self, alias: str, a: DbManifest, b: DbManifest) -> list[DbDelta]:
        return diff_manifests(alias, self._store, a, b)

    def apply(self, plan: sqlite_apply.ApplyPlan) -> sqlite_apply.LiveTxn:
        return sqlite_apply.prepare(self._engine, self._store, plan)

    def commit(self, prepared: sqlite_apply.LiveTxn) -> None:
        sqlite_apply.finalize(prepared)

    def rollback(self, prepared: sqlite_apply.LiveTxn) -> None:
        sqlite_apply.abort(prepared)
