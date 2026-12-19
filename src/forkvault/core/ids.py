"""Injected identifier / randomness providers (I-03). The only module allowed to use randomness."""

from __future__ import annotations

import hashlib
import random
import secrets
from typing import Protocol


class IdProvider(Protocol):
    def new_hex(self, n_bytes: int) -> str: ...


class SystemIdProvider:
    """Production provider: cryptographically random identifiers."""

    def new_hex(self, n_bytes: int) -> str:
        return secrets.token_hex(n_bytes)


class SeededIdProvider:
    """Deterministic provider for tests: ``sha256(seed:counter)`` stream."""

    def __init__(self, seed: str) -> None:
        self._seed = seed
        self._counter = 0

    def new_hex(self, n_bytes: int) -> str:
        self._counter += 1
        material = hashlib.sha256(f"{self._seed}:{self._counter}".encode()).hexdigest()
        while len(material) < n_bytes * 2:
            material += hashlib.sha256(material.encode()).hexdigest()
        return material[: n_bytes * 2]


def new_run_id(ids: IdProvider) -> str:
    return "run_" + ids.new_hex(10)


def new_commit_id(ids: IdProvider) -> str:
    return "cmt_" + ids.new_hex(10)


def seeded_rng(seed: int) -> random.Random:
    """Seeded RNG for callers that need one; never use the global ``random`` module."""
    return random.Random(seed)  # noqa: S311 - not used for security
