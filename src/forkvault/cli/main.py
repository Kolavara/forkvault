"""``forkvault`` CLI: init status log diff compare fork rollback commit verify recover run intents
serve openapi event-schema."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from forkvault.core.errors import ConfigError, ForkVaultError
from forkvault.core.hashing import short
from forkvault.core.intents import render_intent
from forkvault.core.vault import Vault
from forkvault.fs.diff import unified_diff
from forkvault.runtime import init_vault, open_vault

app = typer.Typer(no_args_is_help=True, add_completion=False, help="ForkVault sandbox CLI.")
console = Console(highlight=False, soft_wrap=True)

ProjectOpt = Annotated[Path, typer.Option("--project", "-C", help="Project directory.")]


def _run(action: Callable[[], None]) -> None:
    """Map ForkVault errors to a one-line message and exit code 1 (never a traceback)."""
    try:
        action()
    except ForkVaultError as exc:
        console.print(f"error {exc.code}: {exc.message}")
        raise typer.Exit(code=1) from exc


@app.command()
def init(project: ProjectOpt = Path()) -> None:
    """Ingest the live project as the baseline and create branch ``main``."""

    def go() -> None:
        vault = init_vault(project)
        console.print(f"initialized baseline {short(vault.branch('main').head)} on branch main")

    _run(go)


@app.command()
def status(project: ProjectOpt = Path()) -> None:
    """List branches with their head, status, and generation."""

    def go() -> None:
        vault = open_vault(project)
        table = Table("branch", "head", "seq", "status", "generation")
        for branch in vault.branches():
            seq = vault.node(branch.head).seq
            table.add_row(
                branch.name, short(branch.head), str(seq), branch.status, str(branch.generation)
            )
        console.print(table)

    _run(go)


@app.command()
def log(branch: str = "main", project: ProjectOpt = Path()) -> None:
    """Show the checkpoint chain of a branch, newest first."""

    def go() -> None:
        vault = open_vault(project)
        for node_id, node in vault.log(branch):
            if node.step is None:
                console.print(f"{short(node_id)}  #0  root")
                continue
            action = node.step.action
            line = f"{short(node_id)}  #{node.step.seq}  {node.step.outcome:<10} {action.kind}"
            console.print(f"{line} {action.target}")

    _run(go)


def _print_diff(vault: Vault, a: str, b: str, *, patch: bool) -> None:
    sets = vault.diff(a, b)
    for delta in sets["fs"].fs:
        console.print(f"fs  {delta.op:<6} {delta.path}")
        if patch:
            console.print(unified_diff(vault.services.store, delta), end="")
    for row in sets["db"].db:
        target = row.ddl.name if row.ddl is not None else row.pk
        console.print(f"db  {row.op:<6} {row.db}.{row.table} {target}")
    for _, intent in vault.intent_diff(a, b):
        console.print(f"http {intent.method:<6} {intent.url}")
        if patch:
            body = vault.services.intents.body(intent)
            console.print(render_intent(intent, body), end="", markup=False)


@app.command()
def diff(
    a: str,
    b: str,
    patch: Annotated[bool, typer.Option("--patch", "-p")] = False,
    project: ProjectOpt = Path(),
) -> None:
    """Diff two nodes or branches (FS paths and DB rows)."""
    _run(lambda: _print_diff(open_vault(project), a, b, patch=patch))


@app.command()
def fork(
    new: str,
    source: Annotated[str, typer.Option("--from")] = "main",
    project: ProjectOpt = Path(),
) -> None:
    """Create a new branch from a branch head or node id."""

    def go() -> None:
        branch = open_vault(project).fork(new, source)
        console.print(f"forked {branch.name} at {short(branch.head)}")

    _run(go)


@app.command()
def rollback(branch: str, target: str, project: ProjectOpt = Path()) -> None:
    """Move a branch head back to an ancestor node (live world untouched)."""

    def go() -> None:
        updated = open_vault(project).rollback(branch, target)
        console.print(f"{updated.name} now at {short(updated.head)}")

    _run(go)


@app.command()
def commit(
    branch: str,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Approve the commit.")] = False,
    project: ProjectOpt = Path(),
) -> None:
    """Apply a branch to the live world (drift-checked, journaled, atomic per surface)."""

    def go() -> None:
        approved = yes or typer.confirm(f"Commit branch {branch} to the live project?")
        result = open_vault(project).commit(branch, approved=approved)
        counts = ", ".join(f"{k}={len(v)}" for k, v in result.touched.items())
        console.print(f"{result.outcome} {result.commit_id} ({counts})")

    _run(go)


@app.command()
def verify(branch: str = "main", project: ProjectOpt = Path()) -> None:
    """Re-hash reachable objects and check the workspace matches the head (I-01, I-04)."""

    def go() -> None:
        report = open_vault(project).verify(branch)
        verdict = "ok" if report.ok else "MISMATCH"
        console.print(f"{verdict}: {report.nodes_checked} nodes checked on {branch}")
        if not report.ok:
            raise typer.Exit(code=2)

    _run(go)


@app.command()
def recover(project: ProjectOpt = Path()) -> None:
    """Resolve commits interrupted by a crash, using the journal."""

    def go() -> None:
        actions = open_vault(project).recover()
        for action in actions:
            console.print(f"{action.commit_id}: {action.previous_state} -> {action.outcome}")
        if not actions:
            console.print("nothing to recover")

    _run(go)


def _base_urls(pairs: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for pair in pairs:
        name, sep, url = pair.partition("=")
        if not sep or not name or not url:
            raise ConfigError("--base-url expects NAME=URL", context={"value": name})
        out[name] = url
    return out


@app.command(context_settings={"allow_interspersed_args": False})
def run(
    argv: Annotated[list[str], typer.Argument(help="Command and arguments (after --).")],
    branch: Annotated[str, typer.Option("--branch", "-b")] = "main",
    base_url: Annotated[
        list[str] | None,
        typer.Option("--base-url", help="NAME=URL: point env var NAME at the staging proxy."),
    ] = None,
    project: ProjectOpt = Path(),
) -> None:
    """Run a policy-gated command in a branch workspace as one checkpointed step."""

    def go() -> None:
        with open_vault(project) as vault:
            result = vault.run(branch, argv, base_urls=_base_urls(base_url or []))
            if result.value is not None:
                console.print(result.value.text, end="", markup=False)
            console.print(f"{result.status} {short(result.node_id or '') or '-'}")
            if result.status not in ("ok", "tool_error"):
                console.print(f"error {result.error}", markup=False)
                raise typer.Exit(code=1)

    _run(go)


@app.command()
def intents(branch: str = "main", project: ProjectOpt = Path()) -> None:
    """List the staged HTTP intents of a branch with their flush status."""

    def go() -> None:
        table = Table("intent", "#", "method", "url", "status")
        for intent_id, intent, status in open_vault(project).intents(branch):
            table.add_row(
                short(intent_id), str(intent.seq), intent.method, intent.url, status.state
            )
        console.print(table)

    _run(go)


def _print_compare(vault: Vault, a: str, b: str, *, patch: bool) -> None:
    result = vault.compare(a, b)
    base = short(result.merge_base) if result.merge_base else "none"
    console.print(f"compare {short(result.from_id)} -> {short(result.to_id)} (merge base {base})")
    for delta in result.files:
        console.print(f"fs   {delta.op:<6} {delta.path}")
        if patch:
            console.print(unified_diff(vault.services.store, delta), end="", markup=False)
    for row in result.db:
        target = row.ddl.name if row.ddl is not None else row.pk
        console.print(f"db   {row.op:<6} {row.db}.{row.table} {target}", markup=False)
    for sign, entries in (("-", result.http_only_in_from), ("+", result.http_only_in_to)):
        for entry in entries:
            intent = entry.intent
            console.print(f"http {sign} {intent.method:<6} {intent.url}", markup=False)
    console.print(f"http shared intents: {result.http_shared}")
    if result.empty:
        console.print("no differences")


@app.command()
def compare(
    ref_a: str,
    ref_b: str,
    patch: Annotated[bool, typer.Option("--patch", "-p")] = False,
    project: ProjectOpt = Path(),
) -> None:
    """Unified cross-branch diff: files, DB rows, and staged HTTP intents (- a only, + b only)."""
    _run(lambda: _print_compare(open_vault(project), ref_a, ref_b, patch=patch))


@app.command()
def serve(
    host: str = "127.0.0.1",
    port: int = 8765,
    branch: Annotated[str, typer.Option("--branch", "-b", help="Active branch.")] = "main",
    token: Annotated[
        str | None, typer.Option(envvar="FORKVAULT_TOKEN", help="Bearer token (default: random).")
    ] = None,
    static_dir: Annotated[Path | None, typer.Option(help="Cockpit build to serve.")] = None,
    project: ProjectOpt = Path(),
) -> None:
    """Start the Cockpit API (FastAPI + WebSocket) on loopback."""
    from forkvault.server.launch import (  # noqa: PLC0415
        ServeOptions,
        build_state,
        cockpit_url,
        run_server,
    )

    def go() -> None:
        opts = ServeOptions(project, host, port, branch, token, static_dir)
        state = build_state(opts)
        console.print(f"ForkVault Cockpit API on http://{host}:{port}  (branch {branch})")
        if state.static_dir is not None and state.static_dir.is_dir():
            console.print(f"Cockpit: {cockpit_url(host, port, state.token)}", markup=False)
        else:
            console.print("Cockpit UI not built (cd cockpit && npm ci && npm run build)")
        console.print(f"bearer token: {state.token}", markup=False)
        run_server(state, host, port)

    _run(go)


@app.command()
def openapi(out: Path = Path("docs") / "openapi.json") -> None:
    """Write the deterministic OpenAPI document for the Cockpit API."""
    from forkvault.server.openapi import write_openapi  # noqa: PLC0415

    console.print(f"wrote {write_openapi(out).as_posix()}")


@app.command("event-schema")
def event_schema(out: Path = Path("docs") / "events.schema.json") -> None:
    """Write the deterministic JSON Schema of the telemetry event catalog (Cockpit codegen)."""
    from forkvault.telemetry.jsonschema import write_event_schema  # noqa: PLC0415

    console.print(f"wrote {write_event_schema(out).as_posix()}")


if __name__ == "__main__":  # pragma: no cover
    app()
