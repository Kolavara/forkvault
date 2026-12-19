"""SQLite value codec (ARCHITECTURE §6.2).

INTEGER→int, TEXT→str, NULL→None, REAL→``{"$f": repr}``, BLOB→``{"$blob": hash}`` (bytes in the
CAS), TEXT that is not NFC-normalized→``{"$s": base64(utf-8)}`` so canonical JSON's NFC pass can
never alter stored data.
"""

from __future__ import annotations

import base64
import unicodedata

from forkvault.core.cas import ObjectStore
from forkvault.core.errors import DbError
from forkvault.core.hashing import TAG_BLOB, digest
from forkvault.core.models import EncodedValue


def encode(value: object, store: ObjectStore | None) -> EncodedValue:
    if value is None or (isinstance(value, int) and not isinstance(value, bool)):
        return value
    if isinstance(value, float):
        return {"$f": repr(value)}
    if isinstance(value, str):
        if unicodedata.normalize("NFC", value) == value:
            return value
        return {"$s": base64.b64encode(value.encode("utf-8")).decode("ascii")}
    if isinstance(value, bytes):
        oid = store.put_blob(value) if store is not None else digest(TAG_BLOB, value)
        return {"$blob": oid}
    raise DbError("unsupported SQLite value type", context={"type": type(value).__name__})


def decode(value: EncodedValue, store: ObjectStore) -> object:
    if not isinstance(value, dict):
        return value
    if "$f" in value:
        return float(value["$f"])
    if "$s" in value:
        return base64.b64decode(value["$s"]).decode("utf-8")
    if "$blob" in value:
        return store.get_blob(value["$blob"])
    raise DbError("unknown encoded value", context={"keys": sorted(value)})


def blob_refs(value: EncodedValue) -> list[str]:
    if isinstance(value, dict) and "$blob" in value:
        return [value["$blob"]]
    return []
