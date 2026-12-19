"""Parallel time travel: N branches forked from one checkpoint, mutated concurrently (§20).

Overlapping file paths, the same SQLite row, and staged HTTP intents to the same endpoint on
every branch: no cross-branch bleed, digests independent of completion order, and the live
world unchanged until an explicit commit.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from forkvault.core.errors import BranchExistsError, ParallelBranchError, PolicyDeniedError
from forkvault.core.parallel import run_parallel
from forkvault.core.vault import Vault
from fvhttp import MockUpstream
from fvtest import Project, build_p2_project, new_p2_vault, query, tree_hashes

BRANCHES = ("alpha", "beta", "gamma")


def _script(vault: Vault, url: str, gate: threading.Barrier | None) -> Callable[[str], list[str]]:
    """Three steps per branch, all touching the same file, row, and endpoint."""

    def job(branch: str) -> list[str]:
        if gate is not None:
            gate.wait(timeout=30)
        nodes = []
        write = vault.tool(branch)(lambda ctx, text: ctx.write_text("src/app.py", text))
        nodes.append(write(f"print({branch!r})\n").node_id)

        def sql(ctx: object) -> None:
            ctx.db("app").execute("UPDATE users SET name = ? WHERE id = 1", (branch,))  # type: ignore[attr-defined]
            ctx.db("app").execute("INSERT INTO notes VALUES (?)", (f"note-{branch}",))  # type: ignore[attr-defined]

        nodes.append(vault.tool(branch)(sql)().node_id)
        body = f'{{"branch": "{branch}"}}'.encode()
        nodes.append(
            vault.http(
                branch,
                "POST",
                f"{url}/v1/items",
                headers={"content-type": "application/json"},
                body=body,
            ).node_id
        )
        assert all(nodes), f"a step on {branch} did not checkpoint"
        return [n for n in nodes if n]

    return job


def _assert_isolated(vault: Vault) -> None:
    for name in BRANCHES:
        ws = vault.workspace(name)
        assert (ws / "src" / "app.py").read_text(encoding="utf-8") == f"print({name!r})\n"
        db = ws / "data" / "app.db"
        assert query(db, "SELECT name FROM users WHERE id = 1") == [(name,)]
        notes = {r[0] for r in query(db, "SELECT body FROM notes")}
        assert notes == {"first", "second", f"note-{name}"}
        bodies = [vault.services.intents.body(i) for _, i, _ in vault.intents(name)]
        assert bodies == [f'{{"branch": "{name}"}}'.encode()]
        assert vault.verify(name).ok


def _heads(vault: Vault) -> dict[str, str]:
    return {name: vault.branch(name).head for name in BRANCHES}


def test_parallel_forks_are_isolated_and_order_independent(
    p2_project: Project, tmp_path: Path, upstream: MockUpstream
) -> None:
    live_before = tree_hashes(p2_project.root)
    with new_p2_vault(p2_project) as vault:
        forks = vault.fork_many(BRANCHES, "main")
        assert len({b.fork_point for b in forks}) == 1
        job = _script(vault, upstream.url, threading.Barrier(len(BRANCHES)))
        results = vault.run_parallel(dict.fromkeys(BRANCHES, job))
        assert set(results) == set(BRANCHES)
        _assert_isolated(vault)
        parallel_heads = _heads(vault)
        assert len(set(parallel_heads.values())) == len(BRANCHES)
        assert vault.branch("main").head == forks[0].fork_point
    assert upstream.requests == []
    assert tree_hashes(p2_project.root) == live_before

    for order in (BRANCHES, tuple(reversed(BRANCHES))):  # serial, both completion orders
        other = build_p2_project(tmp_path / ("serial-" + "-".join(order)))
        with new_p2_vault(other) as serial:
            serial.fork_many(BRANCHES, "main")
            run = _script(serial, upstream.url, None)
            for name in order:
                run(name)
            assert _heads(serial) == parallel_heads
    assert upstream.requests == []


@pytest.mark.commits
def test_commit_of_one_parallel_branch_touches_only_that_branch(
    p2_project: Project, upstream: MockUpstream
) -> None:
    with new_p2_vault(p2_project) as vault:
        vault.fork_many(BRANCHES, "main")
        vault.run_parallel(dict.fromkeys(BRANCHES, _script(vault, upstream.url, None)))
        assert upstream.requests == []
        vault.commit("beta", approved=True)
        live = p2_project.root
        assert (live / "src" / "app.py").read_text(encoding="utf-8") == "print('beta')\n"
        assert query(p2_project.db_path, "SELECT name FROM users WHERE id = 1") == [("beta",)]
        assert [r.body for r in upstream.mutating] == [b'{"branch": "beta"}']
        comparison = vault.compare("alpha", "gamma")
        assert {d.path for d in comparison.files} == {"src/app.py"}
        assert [e.intent_id for e in comparison.http_only_in_from] != []
        assert comparison.http_shared == 0


def test_fork_many_validates_names_before_creating_any(p2_vault: Vault) -> None:
    with pytest.raises(BranchExistsError):
        p2_vault.fork_many(["one", "one"])
    p2_vault.fork("two")
    with pytest.raises(BranchExistsError):
        p2_vault.fork_many(["three", "two"])
    assert not p2_vault.services.refs.has_branch("three")


def test_run_parallel_collects_failures_and_keeps_results() -> None:
    def ok(branch: str) -> str:
        return branch.upper()

    def denied(branch: str) -> str:
        raise PolicyDeniedError("nope", context={"rule_id": "test"})

    with pytest.raises(ParallelBranchError) as info:
        run_parallel({"a": ok, "b": denied})
    assert info.value.code == "FV-BR-007"
    assert info.value.context == {"failed": {"b": "FV-POL-001"}}
    assert info.value.results == {"a": "A"}
    assert run_parallel({}) == {}

    def bug(branch: str) -> str:
        raise ZeroDivisionError(branch)

    with pytest.raises(ZeroDivisionError):
        run_parallel({"a": ok, "c": bug})
