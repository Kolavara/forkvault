"""Telemetry hub for the Cockpit WebSocket (ARCHITECTURE §12, §20).

Sources: the server's own ``EventBus`` (the hub is one of its sinks, so events arrive with no
delay) and every other run's append-only ``runs/<run_id>/events.jsonl`` (tailed by :meth:`poll`,
e.g. an agent process running next to the server). Subscribers get the recent history and then
the live stream; :meth:`subscribe` takes both under one lock, so there is no gap and no
duplicate between them.
"""

from __future__ import annotations

import asyncio
import threading
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import ValidationError

from forkvault.core.errors import IntegrityError
from forkvault.telemetry.events import EventEnvelope

DEFAULT_HISTORY = 1000


@dataclass(eq=False)
class Subscription:
    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue[EventEnvelope] = field(default_factory=asyncio.Queue)
    closed: bool = False


class TelemetryHub:
    def __init__(
        self,
        runs_dir: Path | None = None,
        own_run_id: str | None = None,
        *,
        history: int = DEFAULT_HISTORY,
    ) -> None:
        self._runs = runs_dir
        self._own = own_run_id
        self._history: deque[EventEnvelope] = deque(maxlen=history)
        self._subs: list[Subscription] = []
        self._offsets: dict[str, int] = {}
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.failure: IntegrityError | None = None

    def bind(self, runs_dir: Path, own_run_id: str) -> None:
        """Late binding: the hub can be a sink of a vault that is still being opened."""
        self._runs, self._own = runs_dir, own_run_id

    # ------------------------------------------------------------------ sources
    def write(self, event: EventEnvelope) -> None:
        """``EventSink`` for the server's own bus."""
        self.publish(event)

    def publish(self, event: EventEnvelope) -> None:
        with self._lock:
            self._history.append(event)
            for sub in list(self._subs):
                try:
                    sub.loop.call_soon_threadsafe(sub.queue.put_nowait, event)
                except RuntimeError:  # the subscriber's loop is closed: it is gone
                    sub.closed = True
                    self._subs.remove(sub)

    def poll(self) -> int:
        """Tail other runs' JSONL files; returns the number of new events published."""
        if self._runs is None or not self._runs.is_dir():
            return 0
        count = 0
        for path in sorted(self._runs.glob("*/events.jsonl")):
            run_id = path.parent.name
            if run_id == self._own:
                continue
            start = self._offsets.get(run_id, 0)
            with path.open("rb") as handle:
                handle.seek(start)
                data = handle.read()
            complete = data[: data.rfind(b"\n") + 1]
            self._offsets[run_id] = start + len(complete)
            for line in complete.splitlines():
                self.publish(_parse(line, run_id))
                count += 1
        return count

    # ------------------------------------------------------------------ background tailer
    def start(self, interval_seconds: float) -> None:
        if self._thread is not None:
            return
        self._stop.clear()

        def loop() -> None:
            while not self._stop.wait(interval_seconds):
                try:
                    self.poll()
                except IntegrityError as exc:  # surfaced via ``failure``; tailing stops
                    self.failure = exc
                    return

        self.poll()
        self._thread = threading.Thread(target=loop, name="fv-telemetry-tail", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(10)
        self._thread = None

    # ------------------------------------------------------------------ consumers
    def recent(self, *, run_id: str | None = None, after_seq: int = 0) -> list[EventEnvelope]:
        with self._lock:
            return [e for e in self._history if matches(e, run_id, after_seq)]

    def subscribe(
        self, loop: asyncio.AbstractEventLoop, *, run_id: str | None = None, after_seq: int = 0
    ) -> tuple[list[EventEnvelope], Subscription]:
        with self._lock:
            sub = Subscription(loop)
            self._subs.append(sub)
            return [e for e in self._history if matches(e, run_id, after_seq)], sub

    def unsubscribe(self, sub: Subscription) -> None:
        with self._lock:
            sub.closed = True
            if sub in self._subs:
                self._subs.remove(sub)

    @property
    def subscribers(self) -> int:
        with self._lock:
            return len(self._subs)


def matches(event: EventEnvelope, run_id: str | None, after_seq: int) -> bool:
    if run_id is not None and event.run_id != run_id:
        return False
    return run_id is None or event.seq > after_seq


def _parse(line: bytes, run_id: str) -> EventEnvelope:
    try:
        return EventEnvelope.model_validate_json(line)
    except ValidationError as exc:
        raise IntegrityError("corrupt telemetry line", context={"run_id": run_id}) from exc
