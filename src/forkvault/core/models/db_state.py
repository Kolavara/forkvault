"""Logical database snapshot objects and row deltas (ARCHITECTURE §3.1, §6.2).

Hierarchy: ``DbRoot`` (fv.dbmanifest.v1, alias → db digest) → ``DbManifest`` (fv.db.v1, one
database: table refs + secondary schema) → ``DbTable`` (fv.dbtable.v1, schema SQL + rows by PK).
"""

from __future__ import annotations

from typing import Literal

from pydantic import model_validator

from forkvault.core.models.base import EncodedValue, FrozenModel, Hash

SchemaType = Literal["table", "index", "view", "trigger"]


class DbTable(FrozenModel):
    name: str
    sql: str
    columns: tuple[str, ...]  # stored order; ("rowid", ...) when keyed by rowid
    pk: tuple[str, ...]
    rows: tuple[tuple[EncodedValue, ...], ...]  # ordered by pk


class DbTableRef(FrozenModel):
    name: str
    oid: Hash


class DbSchemaObject(FrozenModel):
    type: Literal["index", "view", "trigger"]
    name: str
    tbl_name: str
    sql: str


class DbManifest(FrozenModel):
    tables: tuple[DbTableRef, ...]  # sorted by name
    schema_objects: tuple[DbSchemaObject, ...]  # sorted by (type, name)

    @model_validator(mode="after")
    def _sorted(self) -> DbManifest:
        names = [t.name for t in self.tables]
        if names != sorted(set(names)):
            raise ValueError("manifest tables must be sorted and unique")
        return self

    def table_oid(self, name: str) -> str | None:
        for ref in self.tables:
            if ref.name == name:
                return ref.oid
        return None


class DbRootEntry(FrozenModel):
    alias: str
    digest: Hash


class DbRoot(FrozenModel):
    dbs: tuple[DbRootEntry, ...]  # sorted by alias

    def digest_of(self, alias: str) -> str | None:
        for entry in self.dbs:
            if entry.alias == alias:
                return entry.digest
        return None


class DdlChange(FrozenModel):
    action: Literal["create", "drop"]
    object_type: SchemaType
    name: str
    sql: str | None


class DbDelta(FrozenModel):
    db: str
    table: str
    op: Literal["insert", "update", "delete", "ddl"]
    pk: dict[str, EncodedValue]
    before: dict[str, EncodedValue] | None
    after: dict[str, EncodedValue] | None
    changed_cols: tuple[str, ...]
    ddl: DdlChange | None
