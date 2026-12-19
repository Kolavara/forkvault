"""Shared model bases and constrained types (ARCHITECTURE §4)."""

from __future__ import annotations

from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, StringConstraints

from forkvault.core.hashing import hash_obj
from forkvault.core.relpath import relpath_validator

Hash = Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]
RelPath = Annotated[str, AfterValidator(relpath_validator)]
BranchName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9._-]{0,62}$")]

# Database value encoding (§6.2): INTEGER→int, TEXT→str, NULL→None,
# REAL→{"$f": repr}, BLOB→{"$blob": hash}, non-NFC TEXT→{"$s": base64(utf-8)}.
EncodedValue = int | str | None | dict[str, str]


class FrozenModel(BaseModel):
    """Hashed models: immutable, strict, no unknown keys."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    def content_id(self, tag: str) -> str:
        return hash_obj(tag, self)


class MutableModel(BaseModel):
    """Sidecar records: never part of a hash."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)
