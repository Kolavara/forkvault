"""SQLite logical snapshots, codec, and row diffs (rowid, WITHOUT ROWID, NULL, REAL, BLOB)."""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

import pytest

from forkvault.core.cas import ObjectStore
from forkvault.core.errors import DbError
from forkvault.db.codec import blob_refs, decode, encode
from forkvault.db.sqlite_diff import diff_manifests, row_count, touched_tables
from forkvault.db.sqlite_snapshot import (
    EMPTY_MANIFEST,
    manifest_digest,
    restore,
    snapshot_file,
)
from fvtest import make_db, query


@pytest.fixture
def store(tmp_path: Path) -> ObjectStore:
    return ObjectStore(tmp_path / "objects")


def execute(path: Path, *statements: str) -> None:
    with contextlib.closing(sqlite3.connect(path)) as conn:
        for statement in statements:
            conn.execute(statement)
        conn.commit()


def test_codec_roundtrip(store: ObjectStore) -> None:
    values: list[object] = [None, 0, -5, 2**62, 1.5, float("inf"), "text", "e\u0301", b"\x00\xff"]
    encoded = [encode(v, store) for v in values]
    assert encoded[4] == {"$f": "1.5"}
    assert isinstance(encoded[7], dict)
    assert "$s" in encoded[7]
    assert blob_refs(encoded[8])
    assert not blob_refs(encoded[1])
    assert [decode(e, store) for e in encoded] == values
    with pytest.raises(DbError):
        encode(object(), store)
    with pytest.raises(DbError):
        decode({"$unknown": "x"}, store)
    assert encode(b"x", None) == {"$blob": encode(b"x", store)["$blob"]}  # type: ignore[index]


def test_snapshot_is_deterministic_and_restorable(tmp_path: Path, store: ObjectStore) -> None:
    db = tmp_path / "a.db"
    make_db(db)
    m1, m2 = snapshot_file(db, store), snapshot_file(db, None)
    assert m1 == m2
    assert [t.name for t in m1.tables] == ["api_credentials", "audit_log", "notes", "tags", "users"]
    assert [o.name for o in m1.schema_objects] == ["users_name"]
    copy = tmp_path / "copy.db"
    restore(copy, m1, store)
    assert snapshot_file(copy, None) == m1
    assert query(copy, "SELECT * FROM users ORDER BY id") == query(
        db, "SELECT * FROM users ORDER BY id"
    )
    assert snapshot_file(tmp_path / "missing.db", None) == EMPTY_MANIFEST
    assert manifest_digest(m1, store) == manifest_digest(m1, None)


def diff(tmp_path: Path, store: ObjectStore, *statements: str) -> list:  # type: ignore[type-arg]
    db = tmp_path / "d.db"
    make_db(db)
    before = snapshot_file(db, store)
    execute(db, *statements)
    return diff_manifests("app", store, before, snapshot_file(db, store))


def test_row_diffs_insert_update_delete(tmp_path: Path, store: ObjectStore) -> None:
    deltas = diff(
        tmp_path,
        store,
        "INSERT INTO users VALUES (3, 'cy', 2.25, x'01')",
        "UPDATE users SET score = 0.5, avatar = NULL WHERE id = 1",
        "DELETE FROM users WHERE id = 2",
    )
    ops = [(d.op, d.table, d.pk) for d in deltas]
    assert ops == [
        ("delete", "users", {"id": 2}),
        ("update", "users", {"id": 1}),
        ("insert", "users", {"id": 3}),
    ]
    update = deltas[1]
    assert update.changed_cols == ("score", "avatar")
    assert update.before is not None
    assert update.before["score"] == {"$f": "1.5"}
    assert update.after is not None
    assert update.after["avatar"] is None
    assert deltas[2].after is not None
    assert blob_refs(deltas[2].after["avatar"])
    assert row_count(deltas) == 3
    assert touched_tables(deltas) == ["users"]


def test_without_rowid_and_rowid_tables(tmp_path: Path, store: ObjectStore) -> None:
    deltas = diff(
        tmp_path,
        store,
        "UPDATE tags SET weight = 5 WHERE name = 'red'",
        "INSERT INTO notes VALUES ('third')",
        "DELETE FROM notes WHERE body = 'first'",
    )
    by_table = {(d.table, d.op): d for d in deltas}
    assert by_table[("tags", "update")].pk == {"name": "red"}
    assert by_table[("notes", "insert")].pk == {"rowid": 3}
    assert by_table[("notes", "delete")].pk == {"rowid": 1}


def test_ddl_diffs(tmp_path: Path, store: ObjectStore) -> None:
    deltas = diff(
        tmp_path,
        store,
        "CREATE TABLE extra(id INTEGER PRIMARY KEY)",
        "INSERT INTO extra VALUES (1)",
        "DROP TABLE notes",
        "DROP INDEX users_name",
        "CREATE VIEW v AS SELECT 1",
    )
    ddl = [(d.ddl.action, d.ddl.object_type, d.ddl.name) for d in deltas if d.ddl]
    assert ("create", "table", "extra") in ddl
    assert ("drop", "table", "notes") in ddl
    assert ("drop", "index", "users_name") in ddl
    assert ("create", "view", "v") in ddl
    assert any(d.op == "insert" and d.table == "extra" for d in deltas)


def test_altered_table_strict_vs_display(tmp_path: Path, store: ObjectStore) -> None:
    db = tmp_path / "d.db"
    make_db(db)
    before = snapshot_file(db, store)
    execute(db, "ALTER TABLE notes ADD COLUMN extra TEXT")
    after = snapshot_file(db, store)
    shown = diff_manifests("app", store, before, after)
    assert [d.op for d in shown[:2]] == ["ddl", "ddl"]
    with pytest.raises(DbError) as info:
        diff_manifests("app", store, before, after, strict=True)
    assert info.value.code == "FV-DB-003"


def test_rowid_named_column_is_rejected(tmp_path: Path) -> None:
    db = tmp_path / "r.db"
    make_db(db, "CREATE TABLE weird(rowid TEXT, v TEXT);")
    with pytest.raises(DbError) as info:
        snapshot_file(db, None)
    assert info.value.code == "FV-DB-004"
