"""Crash-recoverable commit journal primitives (ARCHITECTURE §8).

State machine::

    PREPARED ──► FINALIZING ──► DONE
       │  └────► FLUSHING ──► FINALIZING        (Phase 3: HTTP flush)
       └──► ABORTED            FLUSHING ──► PARTIAL

Every transition is an fsynced atomic rewrite, so after a crash the file shows the last state that
was durably reached. ``forkvault recover`` reads all non-terminal journals.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final, Literal

from pydantic import Field, ValidationError

from forkvault.core.errors import CommitFailedError, IntegrityError
from forkvault.core.fsutil import atomic_write_bytes
from forkvault.core.models import BranchName, Hash, MutableModel

JournalState = Literal["PREPARED", "FLUSHING", "FINALIZING", "DONE", "ABORTED", "PARTIAL"]

TRANSITIONS: Final[dict[str, frozenset[str]]] = {
    "PREPARED": frozenset({"FLUSHING", "FINALIZING", "ABORTED"}),
    "FLUSHING": frozenset({"FINALIZING", "PARTIAL"}),
    "FINALIZING": frozenset({"DONE"}),
    "DONE": frozenset(),
    "ABORTED": frozenset(),
    "PARTIAL": frozenset(),
}
TERMINAL: Final = frozenset({"DONE", "ABORTED", "PARTIAL"})


class CommitJournal(MutableModel):
    commit_id: str
    branch: BranchName
    base: Hash
    head: Hash
    state: JournalState = "PREPARED"
    surfaces: list[str] = Field(default_factory=list)
    flushed: list[Hash] = Field(default_factory=list)
    error_code: str | None = None


class JournalStore:
    def __init__(self, directory: Path) -> None:
        self._dir = directory

    def _path(self, commit_id: str) -> Path:
        return self._dir / f"{commit_id}.json"

    def write(self, journal: CommitJournal) -> None:
        atomic_write_bytes(
            self._path(journal.commit_id), journal.model_dump_json(indent=2).encode("utf-8")
        )

    def begin(self, journal: CommitJournal) -> CommitJournal:
        if journal.state != "PREPARED":
            raise CommitFailedError("a journal must start in PREPARED")
        self.write(journal)
        return journal

    def transition(
        self, journal: CommitJournal, state: JournalState, *, error_code: str | None = None
    ) -> CommitJournal:
        if state not in TRANSITIONS[journal.state]:
            raise CommitFailedError(
                "illegal journal transition",
                context={"from": journal.state, "to": state, "commit_id": journal.commit_id},
            )
        updated = journal.model_copy(update={"state": state, "error_code": error_code})
        self.write(updated)
        return updated

    def read(self, commit_id: str) -> CommitJournal:
        try:
            return CommitJournal.model_validate_json(self._path(commit_id).read_bytes())
        except (FileNotFoundError, ValidationError) as exc:
            raise IntegrityError(
                "unreadable commit journal", context={"commit_id": commit_id}
            ) from exc

    def all(self) -> list[CommitJournal]:
        if not self._dir.is_dir():
            return []
        return [self.read(p.stem) for p in sorted(self._dir.glob("*.json"))]

    def pending(self) -> list[CommitJournal]:
        return [j for j in self.all() if j.state not in TERMINAL]
