"""Wiring: build a :class:`Vault` with its policy, stores, and surfaces.

This module sits outside ``core`` so that ``core`` never imports a surface package (the
dependency direction is surfaces → core).
"""

from __future__ import annotations

from pathlib import Path

from forkvault.core.cas import ObjectStore
from forkvault.core.clock import Clock, SystemClock
from forkvault.core.errors import ConfigError
from forkvault.core.ids import IdProvider, SystemIdProvider, new_run_id
from forkvault.core.journal import JournalStore
from forkvault.core.layout import Layout
from forkvault.core.refs import RefStore
from forkvault.core.services import Services
from forkvault.core.surface import Surface
from forkvault.core.vault import Vault
from forkvault.db.surface import DbSurface
from forkvault.fs.selector import build_selector
from forkvault.fs.surface import FsSurface
from forkvault.policy.engine import PolicyEngine
from forkvault.policy.loader import POLICY_FILENAME, LoadedPolicy, default_policy, load_policy
from forkvault.telemetry.bus import EventBus, EventSink, JsonlSink


def _load(project: Path, policy: LoadedPolicy | None) -> LoadedPolicy:
    if policy is not None:
        return policy
    path = project / POLICY_FILENAME
    return load_policy(path) if path.is_file() else default_policy()


def build_services(
    project: Path,
    *,
    policy: LoadedPolicy | None = None,
    clock: Clock | None = None,
    ids: IdProvider | None = None,
    sinks: list[EventSink] | None = None,
) -> Services:
    loaded = _load(project, policy)
    cfg = loaded.policy.project
    root = (project / cfg.root).resolve()
    state_dir = Path(cfg.state_dir)
    state = state_dir if state_dir.is_absolute() else root / state_dir
    layout = Layout(root=root, state=state)
    clock = clock or SystemClock()
    ids = ids or SystemIdProvider()
    run_id = new_run_id(ids)
    store = ObjectStore(layout.objects)
    engine = PolicyEngine(loaded)
    surfaces: list[Surface] = [
        FsSurface(layout, store, engine, build_selector(loaded.policy, root, state)),
        DbSurface(layout, store, engine),
    ]
    all_sinks: list[EventSink] = list(sinks or [])
    if loaded.policy.telemetry.jsonl:
        all_sinks.append(JsonlSink(layout.runs / run_id / "events.jsonl"))
    return Services(
        layout=layout,
        store=store,
        refs=RefStore(layout),
        journal=JournalStore(layout.journal),
        engine=engine,
        surfaces=surfaces,
        bus=EventBus(run_id, clock, all_sinks),
        clock=clock,
        ids=ids,
        run_id=run_id,
    )


def init_vault(
    project: Path,
    *,
    policy: LoadedPolicy | None = None,
    clock: Clock | None = None,
    ids: IdProvider | None = None,
    sinks: list[EventSink] | None = None,
) -> Vault:
    """``forkvault init``: create ``.forkvault/``, ingest the baseline, materialize ``main``."""
    svc = build_services(project, policy=policy, clock=clock, ids=ids, sinks=sinks)
    if svc.layout.is_initialized():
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
) -> Vault:
    svc = build_services(project, policy=policy, clock=clock, ids=ids, sinks=sinks)
    if not svc.layout.is_initialized():
        raise ConfigError("no vault here; run `forkvault init`", code="FV-CFG-005")
    vault = Vault(svc)
    vault.announce()
    return vault
