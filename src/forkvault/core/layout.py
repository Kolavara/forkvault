"""On-disk layout of ``.forkvault/`` (ARCHITECTURE §5)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Final

STORAGE_VERSION: Final = "1"


@dataclass(frozen=True)
class Layout:
    root: Path  # live project root
    state: Path  # state_dir

    @property
    def objects(self) -> Path:
        return self.state / "objects"

    @property
    def refs(self) -> Path:
        return self.state / "refs"

    @property
    def branch_refs(self) -> Path:
        return self.refs / "branches"

    @property
    def baseline_ref(self) -> Path:
        return self.refs / "baseline"

    @property
    def branches(self) -> Path:
        return self.state / "branches"

    @property
    def runs(self) -> Path:
        return self.state / "runs"

    @property
    def journal(self) -> Path:
        return self.state / "journal"

    @property
    def locks(self) -> Path:
        return self.state / "locks"

    @property
    def meta(self) -> Path:
        return self.state / "meta"

    @property
    def intents_status(self) -> Path:
        return self.state / "intents.json"

    @property
    def approvals(self) -> Path:
        return self.state / "approvals"

    @property
    def cassettes(self) -> Path:
        return self.state / "cassettes"

    @property
    def version_file(self) -> Path:
        return self.state / "VERSION"

    def branch_dir(self, branch: str) -> Path:
        return self.branches / branch

    def workspace(self, branch: str) -> Path:
        return self.branch_dir(branch) / "workspace"

    def is_initialized(self) -> bool:
        return self.version_file.is_file()

    def ensure(self) -> None:
        for path in (
            self.objects,
            self.branch_refs,
            self.branches,
            self.runs,
            self.journal,
            self.locks,
            self.meta,
        ):
            path.mkdir(parents=True, exist_ok=True)
        if not self.version_file.exists():
            self.version_file.write_text(STORAGE_VERSION + "\n", encoding="utf-8")
