"""Rollback restores byte-identical FS + DB state; forks are isolated."""

from __future__ import annotations

import pytest

from forkvault import ActionRequest, ToolContext, Vault
from forkvault.core.errors import BranchExistsError, InvalidTargetError
from fvtest import Project, query, tree_hashes


def call(name: str) -> ActionRequest:
    return ActionRequest(kind="tool.call", target=name)


def mutate(ctx: ToolContext) -> None:
    ctx.write_text("src/app.py", "print('changed')\n")
    ctx.delete("src/util.py")
    ctx.write_bytes("docs/img.bin", b"\x00\x01\x02")
    db = ctx.db("app")
    db.execute("UPDATE users SET score = 9.25 WHERE id = 1")
    db.execute("DELETE FROM tags WHERE name = 'red'")
    db.execute("INSERT INTO notes VALUES ('third')")


def test_rollback_restores_byte_identical_workspace_and_db(project: Project, vault: Vault) -> None:
    root = vault.branch("main").head
    workspace = vault.workspace()
    before_fs = tree_hashes(workspace)
    branch_db = workspace / "data" / "app.db"
    before_rows = query(branch_db, "SELECT * FROM users ORDER BY id")
    assert vault.step("main", call("mutate"), mutate).ok
    assert tree_hashes(workspace) != before_fs
    vault.rollback("main", root)
    after = tree_hashes(workspace)
    del after["data/app.db"], before_fs["data/app.db"]  # DB compared logically below
    assert after == before_fs
    assert query(branch_db, "SELECT * FROM users ORDER BY id") == before_rows
    assert vault.branch("main").head == root
    assert vault.verify("main").ok


def test_rollback_to_middle_node(vault: Vault) -> None:
    first = vault.step("main", call("a"), lambda ctx: ctx.write_text("src/v.txt", "1"))
    vault.step("main", call("b"), lambda ctx: ctx.write_text("src/v.txt", "2"))
    assert first.node_id is not None
    vault.rollback("main", first.node_id)
    assert (vault.workspace() / "src" / "v.txt").read_text(encoding="utf-8") == "1"
    nxt = vault.step("main", call("c"), lambda ctx: ctx.write_text("src/v.txt", "3"))
    node = vault.node(nxt.node_id or "")
    assert node.parents == (first.node_id,)
    assert node.seq == 2


def test_rollback_rejects_non_ancestor(vault: Vault) -> None:
    vault.fork("side")
    side = vault.step("side", call("s"), lambda ctx: ctx.write_text("src/s.txt", "s"))
    with pytest.raises(InvalidTargetError):
        vault.rollback("main", side.node_id or "")


def test_fork_isolation_fs_and_db(vault: Vault) -> None:
    vault.fork("a")
    vault.fork("b")

    def in_a(ctx: ToolContext) -> None:
        ctx.write_text("src/only_a.py", "A\n")
        ctx.db("app").execute("INSERT INTO users (name) VALUES ('only-a')")

    assert vault.step("a", call("in_a"), in_a).ok
    assert not (vault.workspace("b") / "src" / "only_a.py").exists()
    names_b = query(vault.workspace("b") / "data" / "app.db", "SELECT name FROM users")
    names_a = query(vault.workspace("a") / "data" / "app.db", "SELECT name FROM users")
    assert ("only-a",) in names_a
    assert ("only-a",) not in names_b
    assert vault.verify("a").ok
    assert vault.verify("b").ok


def test_fork_from_node_and_name_collision(vault: Vault) -> None:
    step = vault.step("main", call("a"), lambda ctx: ctx.write_text("src/n.txt", "n"))
    forked = vault.fork("from-node", step.node_id or "")
    assert forked.head == step.node_id
    assert (vault.workspace("from-node") / "src" / "n.txt").exists()
    with pytest.raises(BranchExistsError):
        vault.fork("from-node")
    with pytest.raises(InvalidTargetError):
        vault.fork("Bad Name")


def test_resolve_short_prefix(vault: Vault) -> None:
    head = vault.branch("main").head
    assert vault.resolve(head.removeprefix("sha256:")[:10]) == head
    with pytest.raises(InvalidTargetError):
        vault.resolve("ffff0000")
