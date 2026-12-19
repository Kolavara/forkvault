"""State digest and well-known empty-surface digests (ARCHITECTURE §3.1)."""

from __future__ import annotations

from typing import Final

from pydantic import model_validator

from forkvault.core.hashing import TAG_DBMANIFEST, TAG_INTENTLOG, TAG_STATE, TAG_TREE, hash_obj
from forkvault.core.models.base import FrozenModel, Hash
from forkvault.core.models.db_state import DbRoot
from forkvault.core.models.http import IntentLog
from forkvault.core.models.tree import Tree

EMPTY_TREE: Final = hash_obj(TAG_TREE, Tree(entries=()))
EMPTY_DB_ROOT: Final = hash_obj(TAG_DBMANIFEST, DbRoot(dbs=()))
EMPTY_INTENT_LOG: Final = hash_obj(TAG_INTENTLOG, IntentLog(intents=()))


def state_root(fs_root: str, db_root: str, http_root: str) -> str:
    """``H(fv.state.v1, canon([fs_root, db_root, http_root]))``."""
    return hash_obj(TAG_STATE, [fs_root, db_root, http_root])


class StateDigest(FrozenModel):
    fs_root: Hash
    db_root: Hash
    http_root: Hash
    root: Hash

    @model_validator(mode="after")
    def _root_matches(self) -> StateDigest:
        if self.root != state_root(self.fs_root, self.db_root, self.http_root):
            raise ValueError("StateDigest.root does not match its components")
        return self

    @classmethod
    def build(cls, fs_root: str, db_root: str, http_root: str = EMPTY_INTENT_LOG) -> StateDigest:
        return cls(
            fs_root=fs_root,
            db_root=db_root,
            http_root=http_root,
            root=state_root(fs_root, db_root, http_root),
        )
