"""Row-level diffs between logical snapshots → ``DbDelta[]`` (ARCHITECTURE §6.2)."""

from __future__ import annotations

from typing import Literal

from forkvault.core.cas import ObjectStore
from forkvault.core.errors import DbError
from forkvault.core.hashing import TAG_DBTABLE, canonical_bytes
from forkvault.core.models import (
    DbDelta,
    DbManifest,
    DbSchemaObject,
    DbTable,
    DdlChange,
    EncodedValue,
)

Row = tuple[EncodedValue, ...]


def _keyed(table: DbTable) -> dict[bytes, Row]:
    idx = [table.columns.index(c) for c in table.pk]
    return {canonical_bytes([row[i] for i in idx]): row for row in table.rows}


def _row_delta(alias: str, table: DbTable, before: Row | None, after: Row | None) -> DbDelta:
    ref = after if after is not None else before
    pk = {c: ref[table.columns.index(c)] for c in table.pk} if ref is not None else {}
    b = dict(zip(table.columns, before, strict=True)) if before is not None else None
    a = dict(zip(table.columns, after, strict=True)) if after is not None else None
    changed: tuple[str, ...] = ()
    op: Literal["insert", "update", "delete"]
    if b is not None and a is not None:
        op = "update"
        changed = tuple(c for c in table.columns if b[c] != a[c])
    else:
        op = "insert" if b is None else "delete"
    return DbDelta(
        db=alias, table=table.name, op=op, pk=pk, before=b, after=a, changed_cols=changed, ddl=None
    )


def diff_tables(alias: str, a: DbTable | None, b: DbTable | None) -> list[DbDelta]:
    """Deletes (in ``a`` order), then updates and inserts (in ``b`` order)."""
    old = _keyed(a) if a is not None else {}
    new = _keyed(b) if b is not None else {}
    out: list[DbDelta] = []
    if a is not None:
        out += [_row_delta(alias, a, row, None) for key, row in old.items() if key not in new]
    if b is not None:
        for key, row in new.items():
            prev = old.get(key)
            if prev != row:
                out.append(_row_delta(alias, b, prev, row))
    return out


def _ddl(alias: str, action: str, obj_type: str, name: str, table: str, ddl: str | None) -> DbDelta:
    change = DdlChange.model_validate(
        {"action": action, "object_type": obj_type, "name": name, "sql": ddl}
    )
    return DbDelta(
        db=alias, table=table, op="ddl", pk={}, before=None, after=None, changed_cols=(), ddl=change
    )


def _diff_schema(alias: str, a: DbManifest, b: DbManifest) -> list[DbDelta]:
    old = {(o.type, o.name): o for o in a.schema_objects}
    new = {(o.type, o.name): o for o in b.schema_objects}
    out: list[DbDelta] = []
    for key, obj in old.items():
        if new.get(key) != obj:
            out.append(_ddl(alias, "drop", obj.type, obj.name, obj.tbl_name, None))
    for key, obj in new.items():
        if old.get(key) != obj:
            out.append(_ddl(alias, "create", obj.type, obj.name, obj.tbl_name, obj.sql))
    return out


def _table_pair(
    alias: str, store: ObjectStore, name: str, a: DbManifest, b: DbManifest, *, strict: bool
) -> list[DbDelta]:
    a_oid, b_oid = a.table_oid(name), b.table_oid(name)
    if a_oid == b_oid:
        return []
    ta = store.get_model(a_oid, TAG_DBTABLE, DbTable) if a_oid else None
    tb = store.get_model(b_oid, TAG_DBTABLE, DbTable) if b_oid else None
    if tb is None:
        return [_ddl(alias, "drop", "table", name, name, None)]
    if ta is None:
        return [_ddl(alias, "create", "table", name, name, tb.sql), *diff_tables(alias, None, tb)]
    if ta.sql != tb.sql or ta.columns != tb.columns:
        if strict:
            raise DbError(
                "altered table definitions are not supported by commit_strategy=rows",
                code="FV-DB-003",
                context={"db": alias, "table": name},
            )
        return [
            _ddl(alias, "drop", "table", name, name, None),
            _ddl(alias, "create", "table", name, name, tb.sql),
            *diff_tables(alias, None, tb),
        ]
    return diff_tables(alias, ta, tb)


def diff_manifests(
    alias: str, store: ObjectStore, a: DbManifest, b: DbManifest, *, strict: bool = False
) -> list[DbDelta]:
    names = sorted({t.name for t in a.tables} | {t.name for t in b.tables})
    out: list[DbDelta] = []
    for name in names:
        out += _table_pair(alias, store, name, a, b, strict=strict)
    return out + _diff_schema(alias, a, b)


def row_count(deltas: list[DbDelta]) -> int:
    return sum(1 for d in deltas if d.op != "ddl")


def touched_tables(deltas: list[DbDelta]) -> list[str]:
    return sorted({d.table for d in deltas})


def schema_by_type(manifest: DbManifest, obj_type: str) -> list[DbSchemaObject]:
    return [o for o in manifest.schema_objects if o.type == obj_type]
