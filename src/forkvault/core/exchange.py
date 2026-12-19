"""Value types exchanged between tools and the gated process / HTTP providers (ARCHITECTURE §13).

``core`` defines the shapes and the provider protocols; ``proc/`` and ``egress/`` implement them
(dependency direction: surfaces → core).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from forkvault.core.models import HttpIntent
    from forkvault.core.surface import StepScope

Headers = tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class ProcOptions:
    stdin: bytes | None = None
    timeout_seconds: float | None = None  # None ⇒ commands.timeout_seconds
    base_urls: Mapping[str, str] = field(default_factory=dict)  # env var → upstream base URL


@dataclass(frozen=True)
class ProcOutcome:
    argv_normalized: str
    exit_code: int | None  # None when the process was killed on timeout
    stdout: bytes
    stderr: bytes
    timed_out: bool = False
    truncated: bool = False
    stdout_blob: str | None = None
    stderr_blob: str | None = None

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out

    @property
    def text(self) -> str:
        return self.stdout.decode("utf-8", errors="replace")


@dataclass(frozen=True)
class HttpRequestSpec:
    method: str
    url: str
    headers: Headers = ()
    body: bytes = b""

    def header(self, name: str) -> str | None:
        wanted = name.lower()
        for key, value in self.headers:
            if key.lower() == wanted:
                return value
        return None


@dataclass(frozen=True)
class HttpReply:
    status: int
    headers: Headers = ()
    body: bytes = b""

    def header(self, name: str) -> str | None:
        wanted = name.lower()
        for key, value in self.headers:
            if key.lower() == wanted:
                return value
        return None

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


@dataclass(frozen=True)
class FlushOutcome:
    ok: bool
    status: int | None
    error: str | None = None
    response_body: bytes = b""


class ProcProvider(Protocol):
    def run(self, scope: StepScope, argv: Sequence[str], options: ProcOptions) -> ProcOutcome: ...


class HttpProvider(Protocol):
    def request(self, scope: StepScope, spec: HttpRequestSpec) -> HttpReply: ...


class IntentFlusher(Protocol):
    """Sends one staged intent at commit time (the only live HTTP write path, I-09)."""

    def flush(self, intent: HttpIntent, body: bytes | None) -> FlushOutcome: ...
