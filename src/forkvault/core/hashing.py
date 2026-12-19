"""Canonical JSON and domain-separated SHA-256 (ARCHITECTURE §3).

``H(tag, payload) = sha256(tag_utf8 || 0x00 || payload)`` rendered as ``"sha256:" + hex``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import unicodedata
from collections.abc import Mapping
from typing import Final

from pydantic import BaseModel

from forkvault.core.errors import CanonicalizationError

TAG_BLOB: Final = "fv.blob.v1"
TAG_TREE: Final = "fv.tree.v1"
TAG_DBTABLE: Final = "fv.dbtable.v1"
TAG_DB: Final = "fv.db.v1"
TAG_DBMANIFEST: Final = "fv.dbmanifest.v1"
TAG_INTENT: Final = "fv.intent.v1"
TAG_INTENTLOG: Final = "fv.intentlog.v1"
TAG_DELTASET: Final = "fv.deltaset.v1"
TAG_DECISION: Final = "fv.decision.v1"
TAG_ACTION: Final = "fv.action.v1"
TAG_STATE: Final = "fv.state.v1"
TAG_NODE: Final = "fv.node.v1"
TAG_RUN: Final = "fv.run.v1"
TAG_EVENT: Final = "fv.event.v1"
TAG_POLICY: Final = "fv.policy.v1"

TAGS: Final = frozenset(
    {
        TAG_BLOB,
        TAG_TREE,
        TAG_DBTABLE,
        TAG_DB,
        TAG_DBMANIFEST,
        TAG_INTENT,
        TAG_INTENTLOG,
        TAG_DELTASET,
        TAG_DECISION,
        TAG_ACTION,
        TAG_STATE,
        TAG_NODE,
        TAG_RUN,
        TAG_EVENT,
        TAG_POLICY,
    }
)

HASH_PREFIX: Final = "sha256:"
SHORT_LEN: Final = 12

type CanonValue = bool | int | str | list[CanonValue] | dict[str, CanonValue] | None


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def _normalize_mapping(obj: Mapping[object, object]) -> dict[str, CanonValue]:
    out: dict[str, CanonValue] = {}
    for key, value in obj.items():
        if not isinstance(key, str):
            raise CanonicalizationError(
                "canonical JSON keys must be strings", context={"key_type": type(key).__name__}
            )
        norm_key = _nfc(key)
        if norm_key in out:
            raise CanonicalizationError("keys collide after NFC normalization")
        out[norm_key] = normalize(value)
    return out


def normalize(obj: object) -> CanonValue:  # noqa: PLR0911 - one return per JSON kind
    """Map a Python value onto the canonical JSON data model (§3)."""
    if obj is None or isinstance(obj, bool | int):
        return obj
    if isinstance(obj, str):
        return _nfc(obj)
    if isinstance(obj, float):
        return {"$f": repr(obj)}
    if isinstance(obj, bytes | bytearray | memoryview):
        return {"$b": base64.b64encode(bytes(obj)).decode("ascii")}
    if isinstance(obj, BaseModel):
        return normalize(obj.model_dump(mode="python"))
    if isinstance(obj, Mapping):
        return _normalize_mapping(obj)
    if isinstance(obj, list | tuple):
        return [normalize(item) for item in obj]
    raise CanonicalizationError(
        "value is not canonically encodable", context={"type": type(obj).__name__}
    )


def canonical_bytes(obj: object) -> bytes:
    """UTF-8, sorted keys, compact separators, no ASCII escaping, NFC strings, no floats."""
    return json.dumps(
        normalize(obj),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def digest(tag: str, payload: bytes) -> str:
    """Domain-separated SHA-256 of ``payload`` under ``tag``."""
    if tag not in TAGS:
        raise CanonicalizationError("unknown hash tag", context={"tag": tag})
    h = hashlib.sha256()
    h.update(tag.encode("utf-8"))
    h.update(b"\x00")
    h.update(payload)
    return HASH_PREFIX + h.hexdigest()


def hash_obj(tag: str, obj: object) -> str:
    return digest(tag, canonical_bytes(obj))


def short(hash_value: str) -> str:
    """Display short form: first 12 hex characters."""
    return hash_value.removeprefix(HASH_PREFIX)[:SHORT_LEN]


def fingerprint(value: str | bytes) -> str:
    """Secret fingerprint (I-10): ``fp:`` + short hash. Never reversible to the value."""
    raw = value.encode("utf-8") if isinstance(value, str) else value
    return "fp:" + short(digest(TAG_BLOB, raw))
