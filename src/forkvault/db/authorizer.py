"""``sqlite3`` authorizer: policy enforcement at statement-prepare time (ARCHITECTURE §6.2).

Denies ``deny_tables`` (read and write), writes to ``readonly_tables``, DDL unless ``allow_ddl``,
ATTACH/DETACH, user transaction control (ForkVault owns the per-step SAVEPOINT), and setting
pragmas outside a small allowlist. Records touched tables. The first denial is kept so the step
is denied even if the tool swallows the resulting ``sqlite3.DatabaseError``.
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Iterator
from typing import Final, Literal

from forkvault.policy.engine import PolicyEngine, Verdict

_WRITE: Final = frozenset({sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE})
_DDL: Final = frozenset(
    {
        sqlite3.SQLITE_CREATE_INDEX,
        sqlite3.SQLITE_CREATE_TABLE,
        sqlite3.SQLITE_CREATE_TEMP_INDEX,
        sqlite3.SQLITE_CREATE_TEMP_TABLE,
        sqlite3.SQLITE_CREATE_TEMP_TRIGGER,
        sqlite3.SQLITE_CREATE_TEMP_VIEW,
        sqlite3.SQLITE_CREATE_TRIGGER,
        sqlite3.SQLITE_CREATE_VIEW,
        sqlite3.SQLITE_CREATE_VTABLE,
        sqlite3.SQLITE_DROP_INDEX,
        sqlite3.SQLITE_DROP_TABLE,
        sqlite3.SQLITE_DROP_TEMP_INDEX,
        sqlite3.SQLITE_DROP_TEMP_TABLE,
        sqlite3.SQLITE_DROP_TEMP_TRIGGER,
        sqlite3.SQLITE_DROP_TEMP_VIEW,
        sqlite3.SQLITE_DROP_TRIGGER,
        sqlite3.SQLITE_DROP_VIEW,
        sqlite3.SQLITE_DROP_VTABLE,
        sqlite3.SQLITE_ALTER_TABLE,
    }
)
_TXN: Final = frozenset({sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_SAVEPOINT})
_ATTACH: Final = frozenset({sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH})
SAFE_PRAGMAS: Final = frozenset({"foreign_keys", "defer_foreign_keys", "case_sensitive_like"})


def _internal_table(name: str | None) -> bool:
    return name is None or name.casefold().startswith("sqlite_")


class StepAuthorizer:
    def __init__(self, alias: str, engine: PolicyEngine) -> None:
        self.alias = alias
        self._engine = engine
        self.internal = False  # ForkVault's own statements bypass policy
        self.written: set[str] = set()
        self.ddl = False
        self.denial: Verdict | None = None

    @contextlib.contextmanager
    def bypass(self) -> Iterator[None]:
        """Run ForkVault's own statements (savepoints, snapshots) without policy checks."""
        self.internal = True
        try:
            yield
        finally:
            self.internal = False

    def __call__(
        self,
        action: int,
        arg1: str | None,
        arg2: str | None,
        db_name: str | None,
        source: str | None,
    ) -> int:
        del db_name, source
        if self.internal:
            return sqlite3.SQLITE_OK
        verdict = self._evaluate(action, arg1, arg2)
        if verdict is None or not verdict.denied:
            return sqlite3.SQLITE_OK
        if self.denial is None:
            self.denial = verdict
        return sqlite3.SQLITE_DENY

    def _evaluate(self, action: int, arg1: str | None, arg2: str | None) -> Verdict | None:
        if action in (sqlite3.SQLITE_READ, *_WRITE):
            if _internal_table(arg1):
                return None
            return self._table(arg1, "read" if action == sqlite3.SQLITE_READ else "write")
        return self._control(action, arg1, arg2)

    def _control(self, action: int, arg1: str | None, arg2: str | None) -> Verdict | None:
        if action in _DDL:
            verdict = self._engine.db_access(self.alias, None, "ddl")
            self.ddl = self.ddl or not verdict.denied
            return verdict
        if action in _TXN:
            return self._engine.db_access(self.alias, None, "transaction")
        if action in _ATTACH:
            return self._engine.db_access(self.alias, None, "attach")
        pragma = (arg1 or "").casefold()
        if action == sqlite3.SQLITE_PRAGMA and arg2 is not None and pragma not in SAFE_PRAGMAS:
            return Verdict("db", "deny", "builtin.db_pragma", f"setting PRAGMA {arg1} is denied")
        return None

    def _table(self, table: str | None, op: Literal["read", "write"]) -> Verdict:
        verdict = self._engine.db_access(self.alias, table, op)
        if op == "write" and not verdict.denied and table is not None:
            self.written.add(table)
        return verdict
