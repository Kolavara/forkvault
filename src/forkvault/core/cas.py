"""Content-addressed object store (ARCHITECTURE §5, I-01).

Objects are stored as raw payload bytes under ``objects/sha256/ab/cdef…``; the object id is
``H(tag, payload)``. Every read re-hashes under the expected tag, so a corrupted, truncated, or
mistyped object raises :class:`IntegrityError`. Raw storage lets read-only workspace paths be
hardlinked to blobs (I-12); object files are made read-only after they are written.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from forkvault.core.errors import IntegrityError, ObjectMissingError
from forkvault.core.fsutil import make_readonly
from forkvault.core.hashing import HASH_PREFIX, TAG_BLOB, canonical_bytes, digest

M = TypeVar("M", bound=BaseModel)
_HEX_LEN = 64


class ObjectStore:
    def __init__(self, objects_dir: Path) -> None:
        self.root = objects_dir
        self._tmp = objects_dir / "tmp"

    def path_of(self, oid: str) -> Path:
        hexd = oid.removeprefix(HASH_PREFIX)
        if len(hexd) != _HEX_LEN or not oid.startswith(HASH_PREFIX):
            raise IntegrityError("malformed object id", context={"object_id": oid})
        return self.root / "sha256" / hexd[:2] / hexd[2:]

    def has(self, oid: str) -> bool:
        return self.path_of(oid).is_file()

    def put(self, tag: str, payload: bytes) -> str:
        """Idempotent write: an existing object is never rewritten (I-01)."""
        oid = digest(tag, payload)
        target = self.path_of(oid)
        if target.exists():
            return oid
        target.parent.mkdir(parents=True, exist_ok=True)
        self._tmp.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=self._tmp)
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            tmp.replace(target)
        except PermissionError:
            # Concurrent writer won the race and the read-only target already exists.
            tmp.unlink()
            if not target.exists():
                raise
            return oid
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                tmp.unlink()
            raise
        make_readonly(target)
        return oid

    def get(self, oid: str, tag: str) -> bytes:
        """Read and re-hash; mismatch ⇒ :class:`IntegrityError` (never auto-repaired)."""
        path = self.path_of(oid)
        try:
            payload = path.read_bytes()
        except FileNotFoundError as exc:
            raise ObjectMissingError("object not found", context={"object_id": oid}) from exc
        actual = digest(tag, payload)
        if actual != oid:
            raise IntegrityError(
                "object hash mismatch",
                context={"object_id": oid, "expected": oid, "actual": actual, "tag": tag},
            )
        return payload

    def put_blob(self, data: bytes) -> str:
        return self.put(TAG_BLOB, data)

    def get_blob(self, oid: str) -> bytes:
        return self.get(oid, TAG_BLOB)

    def put_model(self, tag: str, model: BaseModel) -> str:
        return self.put(tag, canonical_bytes(model))

    def get_model(self, oid: str, tag: str, cls: type[M]) -> M:
        payload = self.get(oid, tag)
        try:
            return cls.model_validate_json(payload)
        except ValidationError as exc:
            raise IntegrityError(
                "object does not match its schema",
                context={"object_id": oid, "model": cls.__name__},
            ) from exc

    def iter_ids(self) -> list[str]:
        """Every stored object id, sorted (used by the derived index rebuild, I-11)."""
        base = self.root / "sha256"
        if not base.is_dir():
            return []
        return sorted(
            HASH_PREFIX + bucket.name + p.name
            for bucket in base.iterdir()
            if bucket.is_dir() and len(bucket.name) == 2
            for p in bucket.iterdir()
            if len(bucket.name + p.name) == _HEX_LEN
        )

    def find_prefix(self, hex_prefix: str) -> list[str]:
        """Resolve an abbreviated id (≥ 4 hex chars) to full ids."""
        hexd = hex_prefix.removeprefix(HASH_PREFIX).lower()
        bucket = self.root / "sha256" / hexd[:2]
        if len(hexd) < 4 or not bucket.is_dir():
            return []
        return sorted(
            HASH_PREFIX + hexd[:2] + p.name for p in bucket.iterdir() if p.name.startswith(hexd[2:])
        )
