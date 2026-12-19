"""In-process event bus: assigns gap-free ``seq``, deterministic ids, and clock timestamps."""

from __future__ import annotations

import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from pydantic import JsonValue, ValidationError

from forkvault.core.clock import Clock, format_ts
from forkvault.core.errors import ForkVaultError
from forkvault.telemetry.events import EventEnvelope, Severity, event_id, validate_data


class EventSink(Protocol):
    def write(self, event: EventEnvelope) -> None: ...


class MemorySink:
    def __init__(self) -> None:
        self.events: list[EventEnvelope] = []

    def write(self, event: EventEnvelope) -> None:
        self.events.append(event)


class JsonlSink:
    """Append-only JSONL (``runs/<run_id>/events.jsonl``)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, event: EventEnvelope) -> None:
        with self.path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(event.to_json() + "\n")
            handle.flush()


class EventBus:
    def __init__(self, run_id: str, clock: Clock, sinks: Sequence[EventSink] = ()) -> None:
        self.run_id = run_id
        self._clock = clock
        self._sinks = list(sinks)
        self._seq = 0
        self._lock = threading.RLock()  # the egress proxy thread emits too

    def add_sink(self, sink: EventSink) -> None:
        self._sinks.append(sink)

    @property
    def last_seq(self) -> int:
        return self._seq

    def emit(
        self,
        event_type: str,
        data: dict[str, JsonValue],
        *,
        branch: str | None = None,
        step_seq: int | None = None,
        node_id: str | None = None,
        severity: Severity = "info",
    ) -> EventEnvelope:
        try:
            validate_data(event_type, data)
        except (ValueError, ValidationError) as exc:
            raise ForkVaultError(
                "invalid telemetry event", code="FV-TEL-001", context={"type": event_type}
            ) from exc
        with self._lock:
            self._seq += 1
            event = EventEnvelope(
                event_id=event_id(self.run_id, self._seq),
                seq=self._seq,
                ts=format_ts(self._clock.now()),
                run_id=self.run_id,
                branch=branch,
                step_seq=step_seq,
                node_id=node_id,
                type=event_type,
                severity=severity,
                data=data,
            )
            for sink in self._sinks:
                sink.write(event)
        return event
