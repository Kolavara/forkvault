"""DAG nodes, step records, and their sidecars (ARCHITECTURE §4)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field, model_validator

from forkvault.core.hashing import TAG_ACTION, TAG_NODE, hash_obj
from forkvault.core.models.base import BranchName, FrozenModel, Hash, MutableModel
from forkvault.core.models.state import StateDigest

ActionKind = Literal[
    "tool.call", "proc.exec", "fs.write", "fs.delete", "db.execute", "http.request", "llm.call"
]


class ActionDigest(FrozenModel):
    kind: ActionKind
    target: str
    args_hash: Hash

    @property
    def action_id(self) -> str:
        return hash_obj(TAG_ACTION, self)


class Usage(FrozenModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    usd: str = "0"


class StepRecord(FrozenModel):
    seq: int = Field(ge=1)
    action: ActionDigest
    decisions: tuple[Hash, ...]
    fs_deltas: Hash
    db_deltas: Hash
    intents_added: tuple[Hash, ...]
    outcome: Literal["ok", "tool_error"]
    usage: Usage


class Node(FrozenModel):
    v: Literal[1] = 1
    kind: Literal["root", "step"]
    parents: tuple[Hash, ...]
    state: StateDigest
    step: StepRecord | None

    @model_validator(mode="after")
    def _shape(self) -> Node:
        if self.kind == "root" and (self.parents or self.step is not None):
            raise ValueError("root nodes have no parents and no step")
        if self.kind == "step" and (len(self.parents) != 1 or self.step is None):
            raise ValueError("step nodes have exactly one parent and a step record")
        return self

    @property
    def node_id(self) -> str:
        return hash_obj(TAG_NODE, self)

    @property
    def seq(self) -> int:
        return 0 if self.step is None else self.step.seq


class NodeMeta(MutableModel):
    node_id: Hash
    run_id: str
    created_at: datetime
    branch_at_creation: BranchName
    labels: list[str] = Field(default_factory=list)
    approvals: list[Hash] = Field(default_factory=list)
