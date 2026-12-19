"""Logical SQLite snapshots: schema + rows ordered by key → ``DbManifest`` / ``DbTable``.

Snapshots are logical (not file bytes), so digests are identical across OSes and SQLite builds.
Internal ``sqlite_%`` tables are excluded; AUTOINCREMENT counters re-derive from row ids on restore.
"""

from __future__ import annotations

import contextlib
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from forkvault.core.cas import ObjectStore
from forkvault.core.errors import DbError
from forkvault.core.fsutil import force_unlink
from forkvault.core.hashing import TAG_DB, TAG_DBTABLE, hash_obj
from forkvault.core.models import DbManifest, DbSchemaObject, DbTable, DbTableRef
from forkvault.db import sql
from forkvault.db.codec import decode, encode

_WITHOUT_ROWID: Final = re.compile(r"\bWITHOUT\s+ROWID\s*;?\s*$", re.IGNORECASE)
_ROWID_NAMES: Final = frozenset({"rowid", "_rowid_", "oid"})
_SCHEMA_ORDER: Final = {"index": 0, "view": 1, "trigger": 2}
EMPTY_MANIFEST: Final = DbManifest(tables=(), schema_objects=())


@dataclass(frozen=True)
class TableShape:
    name: str
    sql: str
    columns: tuple[str, ...]  # as stored (rowid first when keyed by rowid)
    pk: tuple[str, ...]


def list_tables(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    rows = conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type = 'table' "
        "AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' ORDER BY name"
    ).fetchall()
    return [(str(r[0]), str(r[1])) for r in rows]


def schema_objects(conn: sqlite3.Connection) -> tuple[DbSchemaObject, ...]:
    rows = conn.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master "
        "WHERE type IN ('index', 'view', 'trigger') AND sql IS NOT NULL "
        "AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\'"
    ).fetchall()
    objs = [DbSchemaObject(type=r[0], name=r[1], tbl_name=r[2], sql=r[3]) for r in rows]
    return tuple(sorted(objs, key=lambda o: (_SCHEMA_ORDER[o.type], o.name)))


def table_shape(conn: sqlite3.Connection, name: str, create_sql: str) -> TableShape:
    info = conn.execute(sql.table_xinfo(name)).fetchall()
    # table_xinfo: cid, name, type, notnull, dflt_value, pk, hidden (0 = ordinary column)
    columns = tuple(str(r[1]) for r in info if r[6] == 0)
    pk_cols = tuple(str(r[1]) for r in sorted((r for r in info if r[5] > 0), key=lambda r: r[5]))
    if _WITHOUT_ROWID.search(create_sql):
        return TableShape(name, create_sql, columns, pk_cols)
    pk_types = [str(r[2]).upper() for r in info if r[5] > 0]
    if len(pk_cols) == 1 and pk_types == ["INTEGER"]:
        return TableShape(name, create_sql, columns, pk_cols)  # rowid alias
    if any(c.casefold() in _ROWID_NAMES for c in columns):
        raise DbError(
            "tables keyed by rowid may not define a column named rowid/_rowid_/oid",
            code="FV-DB-004",
            context={"table": name},
        )
    return TableShape(name, create_sql, ("rowid", *columns), ("rowid",))


def snapshot_table(conn: sqlite3.Connection, shape: TableShape, store: ObjectStore | None) -> str:
    cursor = conn.execute(sql.select_rows(shape.name, shape.columns, shape.pk))
    rows = tuple(tuple(encode(v, store) for v in row) for row in cursor)
    table = DbTable(name=shape.name, sql=shape.sql, columns=shape.columns, pk=shape.pk, rows=rows)
    if store is None:
        return hash_obj(TAG_DBTABLE, table)
    return store.put_model(TAG_DBTABLE, table)


def snapshot(conn: sqlite3.Connection, store: ObjectStore | None) -> DbManifest:
    refs = tuple(
        DbTableRef(name=name, oid=snapshot_table(conn, table_shape(conn, name, ddl), store))
        for name, ddl in list_tables(conn)
    )
    return DbManifest(tables=refs, schema_objects=schema_objects(conn))


def manifest_digest(manifest: DbManifest, store: ObjectStore | None) -> str:
    if store is None:
        return hash_obj(TAG_DB, manifest)
    return store.put_model(TAG_DB, manifest)


def connect_readonly(path: Path) -> sqlite3.Connection:
    """Open a live database without ever writing to it (``mode=ro``)."""
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, isolation_level=None)


def snapshot_file(path: Path, store: ObjectStore | None) -> DbManifest:
    if not path.is_file():
        return EMPTY_MANIFEST
    with contextlib.closing(connect_readonly(path)) as conn:
        return snapshot(conn, store)


def load_table(store: ObjectStore, oid: str) -> DbTable:
    return store.get_model(oid, TAG_DBTABLE, DbTable)


def restore(path: Path, manifest: DbManifest, store: ObjectStore) -> None:
    """Rebuild a branch-private database file from a logical snapshot (atomic replace)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".fvrestore")
    if tmp.exists():
        force_unlink(tmp)
    with contextlib.closing(sqlite3.connect(tmp, isolation_level=None)) as conn:
        conn.execute("BEGIN")
        for ref in manifest.tables:
            table = load_table(store, ref.oid)
            conn.execute(table.sql)
            conn.executemany(
                sql.insert_row(table.name, table.columns),
                ([decode(v, store) for v in row] for row in table.rows),
            )
        for obj in manifest.schema_objects:
            conn.execute(obj.sql)
        conn.execute("COMMIT")
    for suffix in ("-journal", "-wal", "-shm"):
        sidecar = path.with_name(path.name + suffix)
        if sidecar.exists():
            force_unlink(sidecar)
    tmp.replace(path)
