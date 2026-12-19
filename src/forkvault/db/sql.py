"""SQL text builders. Identifiers are always quoted via :func:`qi`; values are always bound."""

from __future__ import annotations

from collections.abc import Sequence


def qi(name: str) -> str:
    """Quote an SQLite identifier."""
    return '"' + name.replace('"', '""') + '"'


def _cols(columns: Sequence[str]) -> str:
    return ", ".join(qi(c) for c in columns)


def _where(pk: Sequence[str]) -> str:
    return " AND ".join(f"{qi(c)} IS ?" for c in pk)


def select_rows(table: str, columns: Sequence[str], pk: Sequence[str]) -> str:
    return f"SELECT {_cols(columns)} FROM {qi(table)} ORDER BY {_cols(pk)}"  # noqa: S608


def insert_row(table: str, columns: Sequence[str]) -> str:
    marks = ", ".join("?" for _ in columns)
    return f"INSERT INTO {qi(table)} ({_cols(columns)}) VALUES ({marks})"  # noqa: S608


def delete_row(table: str, pk: Sequence[str]) -> str:
    return f"DELETE FROM {qi(table)} WHERE {_where(pk)}"  # noqa: S608


def update_row(table: str, columns: Sequence[str], pk: Sequence[str]) -> str:
    sets = ", ".join(f"{qi(c)} = ?" for c in columns)
    return f"UPDATE {qi(table)} SET {sets} WHERE {_where(pk)}"  # noqa: S608


def drop(object_type: str, name: str) -> str:
    kind = {"table": "TABLE", "index": "INDEX", "view": "VIEW", "trigger": "TRIGGER"}[object_type]
    return f"DROP {kind} IF EXISTS {qi(name)}"


def table_xinfo(table: str) -> str:
    return f"PRAGMA table_xinfo({qi(table)})"
