"""Database surface (SQLite; ``DbAdapter`` protocol for Postgres in Phase 5)."""

from forkvault.db.adapter import DbAdapter, SqliteAdapter
from forkvault.db.surface import DbSurface

__all__ = ["DbAdapter", "DbSurface", "SqliteAdapter"]
