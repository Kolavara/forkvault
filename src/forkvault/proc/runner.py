"""The only module that spawns processes (ruff ``TID251``; ARCHITECTURE §13 *Subprocess/CLI*).

Before every spawn: argv validation → command policy (``default: deny``) → approval →
argv secret scan → argv path scan. A denial raises before ``Popen`` is reached, so denied
commands never spawn (``spawn_count`` lets tests assert it). The child runs with
``cwd = branch workspace``, ``shell=False``, a scrubbed environment (canaries, passthrough only),
and the loopback staging proxy. stdout/stderr are captured up to ``MAX_CAPTURE`` bytes each and
stored in the CAS; file changes are picked up by the FS/DB surfaces at collect time.
"""

from __future__ import annotations

import contextlib
import subprocess
import threading
from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import IO, Final, Protocol

from pydantic import JsonValue

from forkvault.core.approval import Approvals, ApprovalSubject
from forkvault.core.cas import ObjectStore
from forkvault.core.clock import Clock
from forkvault.core.errors import PolicyDeniedError, SecretLeakBlockedError
from forkvault.core.exchange import ProcOptions, ProcOutcome
from forkvault.core.intercept import proc_subject
from forkvault.core.surface import StepScope
from forkvault.policy.engine import PolicyEngine
from forkvault.proc.argv import check_paths, validate_argv
from forkvault.proc.env import Endpoint, build_env
from forkvault.proc.tree import ProcessTree, popen_options
from forkvault.shield.scanner import Shield
from forkvault.telemetry.bus import EventBus

MAX_CAPTURE: Final = 1024 * 1024
_CHUNK: Final = 64 * 1024


class ProxyFactory(Protocol):
    def serving(self, scope: StepScope) -> AbstractContextManager[Endpoint]: ...


class _Capture(threading.Thread):
    """Drains a pipe, keeping at most ``limit`` bytes (so a chatty child never blocks)."""

    def __init__(self, stream: IO[bytes], limit: int) -> None:
        super().__init__(name="fv-proc-capture", daemon=True)
        self._stream = stream
        self._limit = limit
        self.data = bytearray()
        self.truncated = False

    def run(self) -> None:
        with self._stream:
            while chunk := self._stream.read(_CHUNK):
                room = self._limit - len(self.data)
                if room > 0:
                    self.data += chunk[:room]
                self.truncated = self.truncated or len(chunk) > room


def _reap(proc: subprocess.Popen[bytes]) -> None:
    with contextlib.suppress(OSError):
        proc.kill()
    proc.wait()
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream is not None:
            stream.close()


def _feed(stream: IO[bytes] | None, data: bytes) -> None:
    if stream is None:
        return
    with contextlib.suppress(BrokenPipeError, OSError), stream:
        stream.write(data)


@dataclass(frozen=True)
class RunnerDeps:
    engine: PolicyEngine
    shield: Shield
    approvals: Approvals
    proxy: ProxyFactory
    store: ObjectStore
    bus: EventBus
    clock: Clock
    environ: Mapping[str, str]
    live_root: Path


class ProcRunner:
    def __init__(self, deps: RunnerDeps) -> None:
        self._d = deps
        self.spawn_count = 0

    @property
    def proxy(self) -> ProxyFactory:
        return self._d.proxy

    # ------------------------------------------------------------------ ProcProvider
    def run(self, scope: StepScope, argv: Sequence[str], options: ProcOptions) -> ProcOutcome:
        args = validate_argv(argv)
        self._gate(scope, args)
        timeout = options.timeout_seconds or float(self._d.engine.policy.commands.timeout_seconds)
        with self._d.proxy.serving(scope) as endpoint:
            env = build_env(
                parent=self._d.environ,
                cfg=self._d.engine.policy.commands.env,
                shield=self._d.shield,
                endpoint=endpoint,
                base_urls=options.base_urls,
            )
            return self._spawn(scope, args, env, options.stdin, timeout)

    def _gate(self, scope: StepScope, args: list[str]) -> None:
        verdict = self._d.engine.command(args)
        if verdict.denied:
            raise PolicyDeniedError(verdict.reason, context={"rule_id": verdict.rule_id})
        if verdict.effect == "require_approval":
            self._approve(scope, args, verdict.rule_id, verdict.reason)
        if self._d.engine.policy.secrets.scan.argv:
            findings = self._d.shield.scan_action("proc.exec", {"argv": args})
            if findings and self._d.engine.policy.secrets.on_detect == "block":
                raise SecretLeakBlockedError(
                    f"secret detected in {findings[0].location} ({findings[0].fingerprint})",
                    context={"rule_id": findings[0].rule_id},
                )
        check_paths(args, live_root=self._d.live_root, workspace=scope.workspace)

    def _approve(self, scope: StepScope, args: list[str], rule_id: str, reason: str) -> None:
        subject = proc_subject(args)
        with scope.lock:
            if subject in scope.approved:
                return
        item = ApprovalSubject("proc", subject, rule_id, reason)
        resolution = self._d.approvals.ask(scope.branch, scope.seq, item)
        if not resolution.approved:
            raise PolicyDeniedError(
                f"approval rejected: {resolution.reason}",
                code="FV-APR-002",
                context={"rule_id": rule_id},
            )
        with scope.lock:
            scope.approved.add(subject)

    # ------------------------------------------------------------------ spawning
    def _spawn(
        self,
        scope: StepScope,
        args: list[str],
        env: dict[str, str],
        stdin: bytes | None,
        timeout: float,
    ) -> ProcOutcome:
        normalized = proc_subject(args)
        self._emit(scope, "proc.started", {"argv_normalized": normalized, "cwd_rel": "."})
        started = self._d.clock.now()
        self.spawn_count += 1
        try:
            proc = subprocess.Popen(
                args,
                cwd=scope.workspace,
                env=env,
                stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                **popen_options(),
            )
        except OSError as exc:  # e.g. executable not found: the tool failed, policy did not
            message = f"cannot start {normalized}: {type(exc).__name__}".encode()
            return self._finish(scope, normalized, started, (127, b"", message, False, False))
        try:
            tree = ProcessTree(proc)
        except OSError as exc:
            _reap(proc)
            message = f"cannot contain {normalized}: {exc}".encode()
            return self._finish(scope, normalized, started, (127, b"", message, False, False))
        code, timed_out, out, err = self._wait(proc, tree, stdin, timeout)
        truncated = out.truncated or err.truncated
        result = (code, bytes(out.data), bytes(err.data), timed_out, truncated)
        return self._finish(scope, normalized, started, result)

    @staticmethod
    def _wait(
        proc: subprocess.Popen[bytes], tree: ProcessTree, stdin: bytes | None, timeout: float
    ) -> tuple[int | None, bool, _Capture, _Capture]:
        """Wait for the child; then kill whatever is left of its tree (no process outlives
        its step), so the capture threads always see EOF."""
        if proc.stdout is None or proc.stderr is None:  # pragma: no cover - PIPE always set
            raise OSError("subprocess pipes were not created")
        out, err = _Capture(proc.stdout, MAX_CAPTURE), _Capture(proc.stderr, MAX_CAPTURE)
        out.start()
        err.start()
        _feed(proc.stdin, stdin or b"")
        timed_out = False
        try:
            code: int | None = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            code, timed_out = None, True
        try:
            tree.kill()
            proc.wait()
        finally:
            tree.close()
        out.join()
        err.join()
        return code, timed_out, out, err

    def _finish(
        self,
        scope: StepScope,
        normalized: str,
        started: datetime,
        result: tuple[int | None, bytes, bytes, bool, bool],
    ) -> ProcOutcome:
        code, stdout, stderr, timed_out, truncated = result
        stdout_blob = self._d.store.put_blob(stdout) if stdout else None
        stderr_blob = self._d.store.put_blob(stderr) if stderr else None
        elapsed = self._d.clock.now() - started
        self._emit(
            scope,
            "proc.exited",
            {
                "exit_code": code,
                "duration_ms": int(elapsed.total_seconds() * 1000),
                "stdout_blob": stdout_blob,
                "stderr_blob": stderr_blob,
                "timed_out": timed_out,
                "truncated": truncated,
            },
        )
        return ProcOutcome(
            normalized, code, stdout, stderr, timed_out, truncated, stdout_blob, stderr_blob
        )

    def _emit(self, scope: StepScope, event_type: str, data: dict[str, JsonValue]) -> None:
        self._d.bus.emit(event_type, data, branch=scope.branch, step_seq=scope.seq)
