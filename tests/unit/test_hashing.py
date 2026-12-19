"""Canonical JSON (§3): key order, Unicode NFC, no floats; domain-separated SHA-256."""

from __future__ import annotations

import hashlib
import json
import unicodedata

import pytest
from hypothesis import given
from hypothesis import strategies as st

from forkvault.core.errors import CanonicalizationError
from forkvault.core.hashing import (
    TAG_BLOB,
    TAGS,
    canonical_bytes,
    digest,
    fingerprint,
    hash_obj,
    short,
)

json_scalars = st.none() | st.booleans() | st.integers() | st.text()
json_values = st.recursive(
    json_scalars,
    lambda children: (
        st.lists(children, max_size=4) | st.dictionaries(st.text(), children, max_size=4)
    ),
    max_leaves=20,
)


def test_canonical_examples() -> None:
    assert canonical_bytes({"b": 1, "a": [True, None]}) == b'{"a":[true,null],"b":1}'
    assert canonical_bytes("é") == '"é"'.encode()
    assert canonical_bytes(1.5) == b'{"$f":"1.5"}'
    assert canonical_bytes(b"\x00\x01") == b'{"$b":"AAE="}'
    assert canonical_bytes((1, 2)) == canonical_bytes([1, 2])


@given(st.dictionaries(st.text(), json_values, max_size=8))
def test_key_order_does_not_matter(data: dict[str, object]) -> None:
    reordered = dict(reversed(list(data.items())))
    try:
        expected = canonical_bytes(data)
    except CanonicalizationError:
        return  # NFC key collision is rejected deterministically for both orders
    assert canonical_bytes(reordered) == expected


@given(st.text())
def test_strings_are_nfc_normalized(text: str) -> None:
    nfd = unicodedata.normalize("NFD", text)
    assert canonical_bytes(nfd) == canonical_bytes(unicodedata.normalize("NFC", text))
    assert canonical_bytes({nfd: 1}) == canonical_bytes({unicodedata.normalize("NFC", text): 1})


@given(json_values)
def test_output_is_valid_json_without_floats(value: object) -> None:
    try:
        raw = canonical_bytes(value)
    except CanonicalizationError:
        return

    def walk(obj: object) -> None:
        assert not isinstance(obj, float)
        if isinstance(obj, dict):
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)

    walk(json.loads(raw))


@given(st.floats(allow_nan=True, allow_infinity=True))
def test_floats_are_encoded_as_repr(value: float) -> None:
    assert json.loads(canonical_bytes(value)) == {"$f": repr(value)}


def test_rejections() -> None:
    with pytest.raises(CanonicalizationError):
        canonical_bytes({1: "x"})
    with pytest.raises(CanonicalizationError):
        canonical_bytes({"\u0065\u0301": 1, "\u00e9": 2})  # collide after NFC
    with pytest.raises(CanonicalizationError):
        canonical_bytes({1, 2})
    with pytest.raises(CanonicalizationError):
        digest("fv.unknown.v1", b"")


def test_digest_is_domain_separated() -> None:
    expected = "sha256:" + hashlib.sha256(b"fv.blob.v1\x00hello").hexdigest()
    assert digest(TAG_BLOB, b"hello") == expected
    assert len({digest(tag, b"same") for tag in TAGS}) == len(TAGS)
    assert hash_obj(TAG_BLOB, {"a": 1}) == digest(TAG_BLOB, b'{"a":1}')


def test_short_and_fingerprint() -> None:
    value = digest(TAG_BLOB, b"x")
    assert short(value) == value[7:19]
    fp = fingerprint("secret")
    assert fp.startswith("fp:")
    assert len(fp) == 15
    assert "secret" not in fp
    assert fingerprint(b"secret") == fp
