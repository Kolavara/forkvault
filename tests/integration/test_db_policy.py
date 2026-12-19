"""Fail-closed DB policy: deny_tables, readonly_tables, row limit, DDL, transaction control."""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

import pytest

from forkvault import ActionRequest, ToolContext, Vault
from forkvault.core.errors import DbError
from fvtest import BASE_POLICY, build_project, new_vault, query


def call(name: str) -> ActionRequest:
    return ActionRequest(kind="tool.call", target=name)


def sql_step(vault: Vault, *statements: str) -> str:
    def tool(ctx: ToolContext) -> None:
        for statement in statements:
            ctx.db("app").execute(statement)

    head = vault.branch("main").head
    result = vault.step("main", call("sql"), tool)
    if result.status == "denied":
        assert vault.branch("main").head == head  # no Node for denied steps
    return result.status


@pytest.mark.parametrize(
    ("statements", "rule"),
    [
        (["SELECT * FROM api_credentials"], "deny_tables"),
        (["INSERT INTO api_credentials VALUES ('gh', 't')"], "deny_tables"),
        (["UPDATE audit_log SET msg = 'tampered'"], "readonly_tables"),
        (["DELETE FROM audit_log"], "readonly_tables"),
        (["CREATE TABLE extra(x)"], "allow_ddl"),
        (["DROP TABLE notes"], "allow_ddl"),
        (["BEGIN"], "builtin.db_transaction"),
        (["COMMIT"], "builtin.db_transaction"),
        (["ATTACH DATABASE 'other.db' AS other"], "builtin.db_attach"),
        (["PRAGMA journal_mode = WAL"], "builtin.db_pragma"),
    ],
)
def test_denied_statements(vault: Vault, statements: list[str], rule: str) -> None:
    assert sql_step(vault, *statements) == "denied"
    denied = [e for e in vault.services.bus._sinks[0].events if e.type == "step.denied"]  # type: ignore[attr-defined]
    assert rule in str(denied[-1].data["rule_id"])


def test_denial_sticks_even_if_tool_swallows_error(vault: Vault) -> None:
    def tool(ctx: ToolContext) -> None:
        with contextlib.suppress(sqlite3.DatabaseError):
            ctx.db("app").execute("SELECT token FROM api_credentials")
        ctx.db("app").execute("INSERT INTO notes VALUES ('after')")

    head = vault.branch("main").head
    assert vault.step("main", call("swallow"), tool).status == "denied"
    assert vault.branch("main").head == head
    assert ("after",) not in query(vault.workspace() / "data" / "app.db", "SELECT body FROM notes")


def test_row_limit_exceeded_rolls_back_savepoint(vault: Vault) -> None:
    db = vault.workspace() / "data" / "app.db"
    before = query(db, "SELECT count(*) FROM notes")
    rows = ["INSERT INTO notes VALUES ('n')"] * 6
    assert sql_step(vault, *rows) == "denied"
    assert query(db, "SELECT count(*) FROM notes") == before
    assert sql_step(vault, *rows[:5]) == "ok"


def test_allowed_writes_and_pragmas(vault: Vault) -> None:
    assert sql_step(vault, "PRAGMA foreign_keys = ON", "INSERT INTO notes VALUES ('x')") == "ok"
    assert sql_step(vault, "SELECT * FROM audit_log") == "ok"


def test_failed_step_rolls_back_to_savepoint(vault: Vault) -> None:
    db = vault.workspace() / "data" / "app.db"

    def tool(ctx: ToolContext) -> None:
        ctx.db("app").execute("INSERT INTO notes VALUES ('kept-on-tool-error')")
        ctx.write_text("src/locked/x.py", "boom")  # policy denial ⇒ whole step aborted

    assert vault.step("main", call("t"), tool).status == "denied"
    assert ("kept-on-tool-error",) not in query(db, "SELECT body FROM notes")


def test_unknown_alias_is_a_tool_level_forkvault_error(vault: Vault) -> None:
    result = vault.step("main", call("t"), lambda ctx: ctx.db("nope"))
    assert result.status == "aborted"
    assert result.error is not None
    assert result.error["forkvault_error"] == "FV-DB-005"


def _ddl_vault(tmp_path: Path) -> Vault:
    policy = BASE_POLICY.replace(
        "max_rows_changed_per_step: 5", "max_rows_changed_per_step: 5\n    allow_ddl: true"
    )
    return new_vault(build_project(tmp_path / "p", policy))


def test_ddl_allowed_when_configured_and_committed(tmp_path: Path) -> None:
    vault = _ddl_vault(tmp_path)

    def step(ctx: ToolContext) -> None:
        db = ctx.db("app")
        db.execute("CREATE TABLE extra(id INTEGER PRIMARY KEY, v TEXT)")
        db.execute("INSERT INTO extra VALUES (1, 'a')")
        db.execute("CREATE INDEX extra_v ON extra(v)")

    assert vault.step("main", call("ddl"), step).ok
    vault.commit("main")
    live = vault.root / "data" / "app.db"
    assert query(live, "SELECT * FROM extra") == [(1, "a")]
    assert query(live, "SELECT name FROM sqlite_master WHERE name = 'extra_v'") == [("extra_v",)]


def test_executescript_is_denied_because_it_commits(vault: Vault) -> None:
    script = "INSERT INTO notes VALUES ('x');"
    assert (
        vault.step("main", call("s"), lambda ctx: ctx.db("app").executescript(script)).status
        == "denied"
    )


def test_altered_table_definition_cannot_commit(tmp_path: Path) -> None:
    vault = _ddl_vault(tmp_path)
    alter = "ALTER TABLE notes ADD COLUMN extra TEXT"
    assert vault.step("main", call("alter"), lambda ctx: ctx.db("app").execute(alter)).ok
    with pytest.raises(DbError) as info:
        vault.commit("main")
    assert info.value.code == "FV-DB-003"
