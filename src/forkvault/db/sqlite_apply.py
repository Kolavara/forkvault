"""Commit-time apply to a live SQLite database (ARCHITECTURE §6.2, §8). I-09 choke point.

PREPARE: ``BEGIN IMMEDIATE`` → re-check policy → drift check (touched tables, or full) →
``PRAGMA defer_foreign_keys=ON`` → drop live triggers → DDL drops/creates → deletes, updates,
inserts → indexes/views → recreate triggers → verify touched tables equal the head. The
transaction is held open until FINALIZE (``COMMIT``) or ABORT (``ROLLBACK``).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from forkvault.core.cas import ObjectStore
from forkvault.core.errors import DbDeniedError, DriftDetectedError, IntegrityError
from forkvault.core.fsutil import force_unlink
from forkvault.core.models import DbDelta, DbManifest
from forkvault.core.surface import PreparedSurface
from forkvault.db import sql
from forkvault.db.codec import decode
from forkvault.db.sqlite_diff import diff_manifests, schema_by_type, touched_tables
from forkvault.db.sqlite_snapshot import snapshot, snapshot_file
from forkvault.policy.engine import PolicyEngine


@dataclass
class LiveTxn:
    alias: str
    path: Path
    conn: sqlite3.Connection
    created_file: bool


@dataclass
class DbPrepared(PreparedSurface):
    txns: list[LiveTxn] = field(default_factory=list)


@dataclass(frozen=True)
class ApplyPlan:
    alias: str
    path: Path
    base: DbManifest
    head: DbManifest
    full_drift: bool


def check_policy(engine: PolicyEngine, alias: str, deltas: Iterable[DbDelta]) -> None:
    """Commit re-evaluates the plan against the *current* policy (§8 PLAN)."""
    for delta in deltas:
        verdict = engine.db_access(alias, delta.table, "ddl" if delta.op == "ddl" else "write")
        if verdict.denied:
            raise DbDeniedError(verdict.reason, context={"rule_id": verdict.rule_id})


def _drift(conn: sqlite3.Connection, plan: ApplyPlan, tables: list[str]) -> None:
    live = snapshot(conn, None)
    if plan.full_drift:
        drifted = [] if live == plan.base else ["*"]
    else:
        drifted = [t for t in tables if live.table_oid(t) != plan.base.table_oid(t)]
        if live.schema_objects != plan.base.schema_objects:
            drifted.append("<schema>")
    if drifted:
        raise DriftDetectedError(
            "live database changed since the baseline",
            context={"surface": "db", "db": plan.alias, "tables": drifted},
        )


def _apply_rows(conn: sqlite3.Connection, store: ObjectStore, deltas: list[DbDelta]) -> None:
    for op in ("delete", "update", "insert"):
        for d in (x for x in deltas if x.op == op):
            pk_cols = list(d.pk)
            pk_vals = [decode(d.pk[c], store) for c in pk_cols]
            if op == "delete":
                conn.execute(sql.delete_row(d.table, pk_cols), pk_vals)
            elif op == "update" and d.after is not None:
                cols = list(d.changed_cols)
                values = [decode(d.after[c], store) for c in cols]
                conn.execute(sql.update_row(d.table, cols, pk_cols), [*values, *pk_vals])
            elif d.after is not None:
                cols = list(d.after)
                conn.execute(
                    sql.insert_row(d.table, cols), [decode(d.after[c], store) for c in cols]
                )


def _apply(
    conn: sqlite3.Connection, store: ObjectStore, plan: ApplyPlan, deltas: list[DbDelta]
) -> None:
    conn.execute("PRAGMA defer_foreign_keys = ON")
    live_triggers = conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'").fetchall()
    for (name,) in live_triggers:
        conn.execute(sql.drop("trigger", str(name)))
    ddl = [d.ddl for d in deltas if d.ddl is not None and d.ddl.object_type != "trigger"]
    for change in (c for c in ddl if c.action == "drop"):
        conn.execute(sql.drop(change.object_type, change.name))
    for change in (c for c in ddl if c.action == "create" and c.object_type == "table"):
        conn.execute(str(change.sql))
    _apply_rows(conn, store, deltas)
    for change in (c for c in ddl if c.action == "create" and c.object_type != "table"):
        conn.execute(str(change.sql))
    for trigger in schema_by_type(plan.head, "trigger"):
        conn.execute(trigger.sql)


def _verify(conn: sqlite3.Connection, plan: ApplyPlan, tables: list[str]) -> None:
    live = snapshot(conn, None)
    wrong = [t for t in tables if live.table_oid(t) != plan.head.table_oid(t)]
    if wrong:
        raise IntegrityError(
            "applied database does not match the branch head",
            context={"db": plan.alias, "tables": wrong},
        )


def prepare(engine: PolicyEngine, store: ObjectStore, plan: ApplyPlan) -> LiveTxn:
    deltas = diff_manifests(plan.alias, store, plan.base, plan.head, strict=True)
    check_policy(engine, plan.alias, deltas)
    tables = touched_tables(deltas)
    created = not plan.path.exists()
    plan.path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(plan.path, isolation_level=None)
    txn = LiveTxn(plan.alias, plan.path, conn, created)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _drift(conn, plan, tables)
        _apply(conn, store, plan, deltas)
        _verify(conn, plan, tables)
    except BaseException:
        abort(txn)
        raise
    return txn


def finalize(txn: LiveTxn) -> None:
    try:
        txn.conn.execute("COMMIT")
    finally:
        txn.conn.close()


def abort(txn: LiveTxn) -> None:
    try:
        if txn.conn.in_transaction:
            txn.conn.execute("ROLLBACK")
    finally:
        txn.conn.close()
        if txn.created_file and txn.path.exists():
            force_unlink(txn.path)


def already_applied(plan: ApplyPlan, store: ObjectStore) -> bool:
    """Recovery helper: do the touched tables on the live DB already equal the head?"""
    if not plan.path.is_file():
        return not plan.head.tables
    deltas = diff_manifests(plan.alias, store, plan.base, plan.head)
    live = snapshot_file(plan.path, None)
    return all(live.table_oid(t) == plan.head.table_oid(t) for t in touched_tables(deltas))
