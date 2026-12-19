"""Branch refs with compare-and-swap head updates and portable lock files (I-07, I-08)."""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator
from pathlib import Path

from pydantic import ValidationError

from forkvault.core.errors import (
    BranchExistsError,
    BranchNotFoundError,
    GenerationMismatchError,
    IntegrityError,
    LockHeldError,
)
from forkvault.core.fsutil import atomic_write_bytes
from forkvault.core.layout import Layout
from forkvault.core.models import Branch


class RefStore:
    def __init__(self, layout: Layout) -> None:
        self._layout = layout

    def _branch_path(self, name: str) -> Path:
        return self._layout.branch_refs / f"{name}.json"

    @contextlib.contextmanager
    def lock(self, name: str) -> Iterator[None]:
        """Exclusive lock via ``O_CREAT|O_EXCL``. Held locks fail fast (no waiting)."""
        self._layout.locks.mkdir(parents=True, exist_ok=True)
        path = self._layout.locks / f"{name}.lock"
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError as exc:
            raise LockHeldError(
                "lock is held; remove the lock file if its owner crashed",
                context={"lock": name},
            ) from exc
        try:
            os.write(fd, f"pid={os.getpid()}\n".encode())
            os.close(fd)
            yield
        finally:
            with contextlib.suppress(FileNotFoundError):
                path.unlink()

    def read_branch(self, name: str) -> Branch:
        path = self._branch_path(name)
        try:
            raw = path.read_bytes()
        except FileNotFoundError as exc:
            raise BranchNotFoundError("branch not found", context={"branch": name}) from exc
        try:
            return Branch.model_validate_json(raw)
        except ValidationError as exc:
            raise IntegrityError("corrupt branch ref", context={"branch": name}) from exc

    def has_branch(self, name: str) -> bool:
        return self._branch_path(name).is_file()

    def list_branches(self) -> list[Branch]:
        if not self._layout.branch_refs.is_dir():
            return []
        names = sorted(p.stem for p in self._layout.branch_refs.glob("*.json"))
        return [self.read_branch(n) for n in names]

    def create_branch(self, branch: Branch) -> None:
        if self.has_branch(branch.name):
            raise BranchExistsError("branch already exists", context={"branch": branch.name})
        self._write(branch)

    def update_branch(self, branch: Branch, expected_generation: int) -> Branch:
        """CAS on ``generation``: succeeds only if the stored generation is unchanged."""
        current = self.read_branch(branch.name)
        if current.generation != expected_generation:
            raise GenerationMismatchError(
                "branch changed concurrently",
                context={
                    "branch": branch.name,
                    "expected": expected_generation,
                    "actual": current.generation,
                },
            )
        updated = branch.model_copy(update={"generation": expected_generation + 1})
        self._write(updated)
        return updated

    def _write(self, branch: Branch) -> None:
        data = branch.model_dump_json(indent=2).encode("utf-8")
        atomic_write_bytes(self._branch_path(branch.name), data)

    def read_baseline(self) -> str:
        try:
            return self._layout.baseline_ref.read_text(encoding="utf-8").strip()
        except FileNotFoundError as exc:
            raise BranchNotFoundError("baseline ref missing; run `forkvault init`") from exc

    def write_baseline(self, node_id: str) -> None:
        atomic_write_bytes(self._layout.baseline_ref, (node_id + "\n").encode("utf-8"))
