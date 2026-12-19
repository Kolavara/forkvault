"""Database surface: branch-private SQLite copies, per-step SAVEPOINTs, row deltas, commit."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import JsonValue

from forkvault.core.cas import ObjectStore
from forkvault.core.errors import CommitFailedError, ConfigError, DbDeniedError, DbError
from forkvault.core.hashing import TAG_DB, TAG_DBMANIFEST, TAG_DELTASET, hash_obj
from forkvault.core.layout import Layout
from forkvault.core.models import DbDelta, DbManifest, DbRoot, DbRootEntry, DeltaSet, StateDigest
from forkvault.core.surface import PreparedSurface, StepScope, SurfaceResult
from forkvault.db import sqlite_apply
from forkvault.db.adapter import SqliteAdapter
from forkvault.db.authorizer import StepAuthorizer
from forkvault.db.codec import blob_refs
from forkvault.db.sqlite_diff import row_count, touched_tables
from forkvault.db.sqlite_snapshot import EMPTY_MANIFEST, load_table, manifest_digest
from forkvault.policy.engine import PolicyEngine
from forkvault.policy.schema import DatabaseCfg
from forkvault.telemetry.events import INLINE_DELTA_LIMIT


@dataclass
class _Open:
    conn: sqlite3.Connection
    auth: StepAuthorizer


FileSignature = tuple[int, int, bytes, int, int]


def file_signature(path: Path) -> FileSignature:
    """Cheap change detector for writers outside the step connection (e.g. a subprocess):
    size + mtime + SQLite's file change counter (header bytes 24..28) + the WAL file's stat."""
    if not path.is_file():
        return (-1, -1, b"", -1, -1)
    st = path.stat()
    with path.open("rb") as handle:
        handle.seek(24)
        counter = handle.read(4)
    wal = path.with_name(path.name + "-wal")
    wal_st = wal.stat() if wal.is_file() else None
    wal_sig = (wal_st.st_size, wal_st.st_mtime_ns) if wal_st is not None else (-1, -1)
    return (st.st_size, st.st_mtime_ns, counter, *wal_sig)


@dataclass
class _DbStep:
    savepoint: str
    parent: DbRoot
    open: dict[str, _Open] = field(default_factory=dict)
    signatures: dict[str, FileSignature] = field(default_factory=dict)


class DbSurface:
    def __init__(self, layout: Layout, store: ObjectStore, engine: PolicyEngine) -> None:
        self._layout = layout
        self._store = store
        self._engine = engine
        self._adapter = SqliteAdapter(store, engine)
        self._dbs: tuple[DatabaseCfg, ...] = engine.policy.databases
        for db in self._dbs:
            if db.adapter != "sqlite":
                raise ConfigError("only the sqlite adapter is available before Phase 5")
        self._steps: dict[tuple[str, int], _DbStep] = {}

    @property
    def name(self) -> Literal["db"]:
        return "db"

    @property
    def aliases(self) -> list[str]:
        return [db.alias for db in self._dbs]

    def root_of(self, state: StateDigest) -> str:
        return state.db_root

    # ------------------------------------------------------------------ object helpers
    def load_root(self, oid: str) -> DbRoot:
        return self._store.get_model(oid, TAG_DBMANIFEST, DbRoot)

    def manifest(self, digest: str | None) -> DbManifest:
        if digest is None:
            return EMPTY_MANIFEST
        return self._store.get_model(digest, TAG_DB, DbManifest)

    def _manifest_for(self, root: DbRoot, alias: str) -> DbManifest:
        return self.manifest(root.digest_of(alias))

    def _put_root(self, digests: dict[str, str], *, store: bool = True) -> str:
        root = DbRoot(dbs=tuple(DbRootEntry(alias=a, digest=digests[a]) for a in sorted(digests)))
        return (
            self._store.put_model(TAG_DBMANIFEST, root) if store else hash_obj(TAG_DBMANIFEST, root)
        )

    def live_path(self, db: DatabaseCfg) -> Path:
        return self._layout.root / db.path

    def branch_path(self, branch: str, db: DatabaseCfg) -> Path:
        return self._layout.workspace(branch) / db.path

    # ------------------------------------------------------------------ baseline / branches
    def ingest_live(self) -> str:
        digests = {
            db.alias: manifest_digest(self._adapter.snapshot_live(self.live_path(db)), self._store)
            for db in self._dbs
        }
        return self._put_root(digests)

    def materialize(self, branch: str, root: str) -> None:
        target = self.load_root(root)
        for db in self._dbs:
            dest = self.branch_path(branch, db)
            digest = target.digest_of(db.alias)
            current = manifest_digest(self._adapter.snapshot_hash_only(dest), None)
            if dest.exists() and current == digest:
                continue
            self._adapter.open_branch(dest, self.manifest(digest))

    def discard(self, branch: str) -> None:
        for db in self._dbs:
            path = self.branch_path(branch, db)
            if path.exists():
                path.unlink()

    # ------------------------------------------------------------------ step lifecycle
    def begin_step(self, scope: StepScope) -> None:
        step = _DbStep(
            savepoint=f"fv_step_{scope.seq}", parent=self.load_root(scope.parent.db_root)
        )
        self._steps[scope.key] = step
        for db in self._dbs:
            auth = StepAuthorizer(db.alias, self._engine)
            path = self.branch_path(scope.branch, db)
            step.signatures[db.alias] = file_signature(path)
            conn = self._adapter.connect_step(path, auth, step.savepoint)
            step.open[db.alias] = _Open(conn, auth)

    def _changed_outside(self, scope: StepScope, step: _DbStep, alias: str) -> bool:
        db = self._cfg(alias)
        return file_signature(self.branch_path(scope.branch, db)) != step.signatures.get(alias)

    def _cfg(self, alias: str) -> DatabaseCfg:
        for db in self._dbs:
            if db.alias == alias:
                return db
        raise DbError("unknown database alias", code="FV-DB-005", context={"db": alias})

    def connection(self, scope: StepScope, alias: str) -> sqlite3.Connection:
        step = self._steps.get(scope.key)
        if step is None or alias not in step.open:
            raise DbError("unknown database alias", code="FV-DB-005", context={"db": alias})
        return step.open[alias].conn

    def collect(self, scope: StepScope) -> SurfaceResult:
        step = self._steps[scope.key]
        digests: dict[str, str] = {}
        all_deltas: list[DbDelta] = []
        events: list[tuple[str, dict[str, JsonValue]]] = []
        for alias, handle in step.open.items():
            parent_digest = step.parent.digest_of(alias)
            outside = self._changed_outside(scope, step, alias)
            digest, deltas = self._collect_one(alias, handle, parent_digest, outside=outside)
            digests[alias] = digest
            all_deltas += deltas
            if deltas:
                events.append(("db.delta", _event(alias, deltas)))
        root = self._put_root(digests)
        deltaset = self._store.put_model(TAG_DELTASET, DeltaSet(surface="db", db=tuple(all_deltas)))
        return SurfaceResult(root, deltaset, len(all_deltas), tuple(events))

    def _collect_one(
        self, alias: str, handle: _Open, parent_digest: str | None, *, outside: bool
    ) -> tuple[str, list[DbDelta]]:
        auth = handle.auth
        if auth.denial is not None:
            raise DbDeniedError(auth.denial.reason, context={"rule_id": auth.denial.rule_id})
        if not handle.conn.in_transaction:
            raise DbDeniedError(
                "the step's SAVEPOINT was ended by the tool",
                context={"rule_id": "builtin.db_transaction"},
            )
        if not auth.written and not auth.ddl and not outside and parent_digest is not None:
            return parent_digest, []
        with auth.bypass():
            manifest = self._adapter.digest(handle.conn)
        deltas = self._adapter.diff(alias, self.manifest(parent_digest), manifest)
        self._enforce_posthoc(alias, deltas)
        verdict = self._engine.db_rows(alias, row_count(deltas))
        if verdict.denied:
            raise DbDeniedError(
                verdict.reason, code="FV-DB-001", context={"rule_id": verdict.rule_id}
            )
        return manifest_digest(manifest, self._store), deltas

    def _enforce_posthoc(self, alias: str, deltas: list[DbDelta]) -> None:
        """Writers outside the authorized connection (subprocesses) get the same table policy
        after the fact; a violation denies the step and the branch copy is rebuilt (§6.2)."""
        for delta in deltas:
            if delta.op == "ddl":
                verdict = self._engine.db_access(alias, None, "ddl")
            else:
                verdict = self._engine.db_access(alias, delta.table, "write")
            if verdict.denied:
                raise DbDeniedError(
                    f"{verdict.reason} (table {delta.table})", context={"rule_id": verdict.rule_id}
                )

    def release(self, scope: StepScope) -> None:
        step = self._steps.pop(scope.key, None)
        if step is None:
            return
        for handle in step.open.values():
            try:
                with handle.auth.bypass():
                    self._adapter.release(handle.conn, step.savepoint)
            finally:
                handle.conn.close()

    def abort(self, scope: StepScope) -> None:
        step = self._steps.pop(scope.key, None)
        if step is None:
            return
        for db in self._dbs:
            handle = step.open.get(db.alias)
            if handle is None:
                continue
            rebuild = self._changed_outside(scope, step, db.alias)
            try:
                with handle.auth.bypass():
                    self._adapter.rollback_to(handle.conn, step.savepoint)
            except sqlite3.Error:
                rebuild = True  # savepoint gone: rebuild the branch copy from the parent
            finally:
                handle.conn.close()
            if rebuild:  # also undoes commits made by a subprocess outside the SAVEPOINT
                manifest = self._manifest_for(step.parent, db.alias)
                self._adapter.open_branch(self.branch_path(scope.branch, db), manifest)

    # ------------------------------------------------------------------ verification / diff
    def recompute(self, branch: str) -> str:
        digests = {
            db.alias: manifest_digest(
                self._adapter.snapshot_hash_only(self.branch_path(branch, db)), None
            )
            for db in self._dbs
        }
        return self._put_root(digests, store=False)

    def verify_objects(self, root: str) -> None:
        for entry in self.load_root(root).dbs:
            for ref in self.manifest(entry.digest).tables:
                table = load_table(self._store, ref.oid)
                for row in table.rows:
                    for value in row:
                        for blob in blob_refs(value):
                            self._store.get_blob(blob)

    def diff(self, a_root: str, b_root: str) -> DeltaSet:
        a, b = self.load_root(a_root), self.load_root(b_root)
        deltas: list[DbDelta] = []
        for db in self._dbs:
            ma, mb = self._manifest_for(a, db.alias), self._manifest_for(b, db.alias)
            if ma != mb:
                deltas += self._adapter.diff(db.alias, ma, mb)
        return DeltaSet(surface="db", db=tuple(deltas))

    # ------------------------------------------------------------------ commit (I-09)
    def _plans(self, base_root: str, head_root: str) -> list[sqlite_apply.ApplyPlan]:
        base, head = self.load_root(base_root), self.load_root(head_root)
        full = self._engine.policy.commit.drift_check == "full"
        return [
            sqlite_apply.ApplyPlan(
                db.alias,
                self.live_path(db),
                self._manifest_for(base, db.alias),
                self._manifest_for(head, db.alias),
                full,
            )
            for db in self._dbs
            if base.digest_of(db.alias) != head.digest_of(db.alias)
        ]

    def prepare_commit(self, commit_id: str, base_root: str, head_root: str) -> PreparedSurface:
        prepared = sqlite_apply.DbPrepared(surface="db", commit_id=commit_id)
        try:
            for plan in self._plans(base_root, head_root):
                prepared.txns.append(self._adapter.apply(plan))
                prepared.touched.append(plan.alias)
        except BaseException:
            self.abort_commit(prepared)
            raise
        return prepared

    def finalize_commit(self, prepared: PreparedSurface) -> None:
        for txn in _as_db(prepared).txns:
            self._adapter.commit(txn)

    def abort_commit(self, prepared: PreparedSurface) -> None:
        for txn in _as_db(prepared).txns:
            self._adapter.rollback(txn)

    def recover(self, commit_id: str, base_root: str, head_root: str, *, redo: bool) -> None:
        """PREPARED ⇒ nothing to do (SQLite rolls back the dead transaction). FINALIZING ⇒ redo."""
        del commit_id  # live SQLite transactions are not keyed by commit id
        if not redo:
            return
        for plan in self._plans(base_root, head_root):
            if not sqlite_apply.already_applied(plan, self._store):
                self._adapter.commit(self._adapter.apply(plan))


def _event(alias: str, deltas: list[DbDelta]) -> dict[str, JsonValue]:
    inline: list[JsonValue] = [d.model_dump(mode="json") for d in deltas[:INLINE_DELTA_LIMIT]]
    tables: list[JsonValue] = list(touched_tables(deltas))
    return {
        "db": alias,
        "deltas": inline,
        "truncated": len(deltas) > INLINE_DELTA_LIMIT,
        "tables_touched": tables,
    }


def _as_db(prepared: PreparedSurface) -> sqlite_apply.DbPrepared:
    if not isinstance(prepared, sqlite_apply.DbPrepared):
        raise CommitFailedError("prepared handle does not belong to the db surface")
    return prepared
