"""Wiring: build a :class:`Vault` with its policy, stores, surfaces, shield, gate, and runner.

This module sits outside ``core`` so that ``core`` never imports a surface package (the
dependency direction is surfaces → core).
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from forkvault.core.approval import (
    ApprovalBroker,
    Approvals,
    InteractiveBroker,
    StaticBroker,
)
from forkvault.core.approval_queue import ApprovalQueue, QueueBroker
from forkvault.core.cas import ObjectStore
from forkvault.core.clock import Clock, SystemClock
from forkvault.core.errors import ConfigError
from forkvault.core.ids import IdProvider, SystemIdProvider, new_run_id
from forkvault.core.intents import IntentQueue
from forkvault.core.journal import JournalStore
from forkvault.core.layout import Layout
from forkvault.core.refs import RefStore
from forkvault.core.services import Services
from forkvault.core.surface import Surface
from forkvault.core.vault import Vault
from forkvault.db.surface import DbSurface
from forkvault.egress.cassette import Cassette
from forkvault.egress.flush import HttpFlusher
from forkvault.egress.gate import EgressGate, GateDeps
from forkvault.egress.proxy import EgressProxy
from forkvault.egress.reads import ReadPath
from forkvault.egress.upstream import Upstream
from forkvault.fs.selector import build_selector
from forkvault.fs.surface import FsSurface
from forkvault.policy.engine import PolicyEngine
from forkvault.policy.ledger import RunLedger
from forkvault.policy.loader import POLICY_FILENAME, LoadedPolicy, default_policy, load_policy
from forkvault.policy.schema import ApprovalsCfg
from forkvault.proc.runner import ProcRunner, RunnerDeps
from forkvault.shield.known import load_known
from forkvault.shield.scanner import Shield
from forkvault.telemetry.bus import EventBus, EventSink, JsonlSink


@dataclass(frozen=True)
class RuntimeOptions:
    """Injection points beyond policy/clock/ids/sinks (tests, server, CLI)."""

    approvals: ApprovalBroker | None = None  # None ⇒ from ``approvals.mode``
    environ: Mapping[str, str] | None = None  # None ⇒ ``os.environ``
    interactive: bool | None = None  # None ⇒ ``sys.stdin.isatty()``
    approval_queue: bool = False  # True ⇒ approvals wait in ``.forkvault/approvals/`` (Cockpit)


def broker_from_config(
    cfg: ApprovalsCfg, environ: Mapping[str, str], *, interactive: bool
) -> ApprovalBroker:
    """``auto_approve`` is refused unless FORKVAULT_TEST=1; a non-TTY ``interactive`` denies."""
    if cfg.mode == "auto_deny":
        return StaticBroker(approve=False, by="auto_deny")
    if cfg.mode == "auto_approve":
        if environ.get("FORKVAULT_TEST") != "1":
            raise ConfigError(
                "approvals.mode auto_approve requires FORKVAULT_TEST=1", code="FV-CFG-002"
            )
        return StaticBroker(approve=True, by="auto_approve")
    if not interactive:
        return StaticBroker(approve=False, by="non_interactive")
    return InteractiveBroker(input, timeout_seconds=cfg.timeout_seconds)


def _load(project: Path, policy: LoadedPolicy | None) -> LoadedPolicy:
    if policy is not None:
        return policy
    path = project / POLICY_FILENAME
    return load_policy(path) if path.is_file() else default_policy()


@dataclass(frozen=True)
class _Core:
    layout: Layout
    store: ObjectStore
    engine: PolicyEngine
    bus: EventBus
    intents: IntentQueue
    approvals: Approvals
    ledger: RunLedger
    clock: Clock
    ids: IdProvider
    run_id: str


@dataclass(frozen=True)
class _Io:
    shield: Shield
    gate: EgressGate
    runner: ProcRunner
    flusher: HttpFlusher
    closers: tuple[Callable[[], None], ...]


def _wire_io(core: _Core, environ: Mapping[str, str]) -> _Io:
    policy = core.engine.policy
    run_id = core.run_id
    shield = Shield(policy.secrets, load_known(core.layout.root, policy.secrets, environ, run_id))
    upstream = Upstream(float(policy.http.flush.timeout_seconds))
    reads = ReadPath(policy, shield, Cassette(core.layout.cassettes), upstream, core.bus)
    gate = EgressGate(
        GateDeps(
            core.engine,
            shield,
            core.intents,
            core.store,
            core.bus,
            core.approvals,
            core.ledger,
            reads,
        )
    )
    proxy = EgressProxy(gate, core.ids, bind=policy.http.proxy.bind, port=policy.http.proxy.port)
    runner = ProcRunner(
        RunnerDeps(
            core.engine,
            shield,
            core.approvals,
            proxy,
            core.store,
            core.bus,
            core.clock,
            environ,
            core.layout.root,
        )
    )
    flusher = HttpFlusher(policy, shield, upstream)
    return _Io(shield, gate, runner, flusher, (upstream.close, proxy.close))


def build_services(
    project: Path,
    *,
    policy: LoadedPolicy | None = None,
    clock: Clock | None = None,
    ids: IdProvider | None = None,
    sinks: list[EventSink] | None = None,
    options: RuntimeOptions | None = None,
) -> Services:
    opts = options or RuntimeOptions()
    environ = opts.environ if opts.environ is not None else dict(os.environ)
    loaded = _load(project, policy)
    cfg = loaded.policy.project
    root = (project / cfg.root).resolve()
    state_dir = Path(cfg.state_dir)
    layout = Layout(root=root, state=state_dir if state_dir.is_absolute() else root / state_dir)
    clock = clock or SystemClock()
    ids = ids or SystemIdProvider()
    run_id = new_run_id(ids)
    store = ObjectStore(layout.objects)
    engine = PolicyEngine(loaded)
    surfaces: list[Surface] = [
        FsSurface(layout, store, engine, build_selector(loaded.policy, root, layout.state)),
        DbSurface(layout, store, engine),
    ]
    all_sinks: list[EventSink] = list(sinks or [])
    if loaded.policy.telemetry.jsonl:
        all_sinks.append(JsonlSink(layout.runs / run_id / "events.jsonl"))
    bus = EventBus(run_id, clock, all_sinks)
    interactive = opts.interactive if opts.interactive is not None else sys.stdin.isatty()
    broker = opts.approvals
    if broker is None and opts.approval_queue:
        queue = ApprovalQueue(layout.approvals, clock)
        broker = QueueBroker(queue, timeout_seconds=loaded.policy.approvals.timeout_seconds)
    if broker is None:
        broker = broker_from_config(loaded.policy.approvals, environ, interactive=interactive)
    core = _Core(
        layout,
        store,
        engine,
        bus,
        IntentQueue(store, layout.intents_status),
        Approvals(broker, bus),
        RunLedger(engine.budget, clock, layout.runs / run_id / "run.json"),
        clock,
        ids,
        run_id,
    )
    io = _wire_io(core, environ)
    return Services(
        layout=layout,
        store=store,
        refs=RefStore(layout),
        journal=JournalStore(layout.journal),
        engine=engine,
        surfaces=surfaces,
        bus=bus,
        clock=clock,
        ids=ids,
        run_id=run_id,
        intents=core.intents,
        ledger=core.ledger,
        approvals=core.approvals,
        scanner=io.shield,
        proc=io.runner,
        http=io.gate,
        flusher=io.flusher,
        closers=list(io.closers),
    )


def init_vault(
    project: Path,
    *,
    policy: LoadedPolicy | None = None,
    clock: Clock | None = None,
    ids: IdProvider | None = None,
    sinks: list[EventSink] | None = None,
    options: RuntimeOptions | None = None,
) -> Vault:
    """``forkvault init``: create ``.forkvault/``, ingest the baseline, materialize ``main``."""
    svc = build_services(project, policy=policy, clock=clock, ids=ids, sinks=sinks, options=options)
    if svc.layout.is_initialized():
        svc.close()
        raise ConfigError("vault is already initialized", code="FV-CFG-004")
    svc.layout.ensure()
    vault = Vault(svc)
    vault.initialize()
    return vault


def open_vault(
    project: Path,
    *,
    policy: LoadedPolicy | None = None,
    clock: Clock | None = None,
    ids: IdProvider | None = None,
    sinks: list[EventSink] | None = None,
    options: RuntimeOptions | None = None,
) -> Vault:
    svc = build_services(project, policy=policy, clock=clock, ids=ids, sinks=sinks, options=options)
    if not svc.layout.is_initialized():
        svc.close()
        raise ConfigError("no vault here; run `forkvault init`", code="FV-CFG-005")
    vault = Vault(svc)
    vault.announce()
    return vault
