"""ATOMIC_COMMIT for FS + DB: zero live mutation before commit, drift aborts, journal states."""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

import pytest

from forkvault import ActionRequest, ToolContext, Vault
from forkvault.core.errors import (
    ApprovalRequiredError,
    BranchStateError,
    DbDeniedError,
    DriftDetectedError,
)
from forkvault.policy import load_policy_text
from fvtest import BASE_POLICY, Project, build_project, new_vault, query, tree_hashes


def call(name: str) -> ActionRequest:
    return ActionRequest(kind="tool.call", target=name)


def mutate(ctx: ToolContext) -> None:
    ctx.write_text("src/app.py", "print('v2')\n")
    ctx.write_text("src/pkg/new.py", "NEW = True\n")
    ctx.delete("docs/guide.md")
    db = ctx.db("app")
    db.execute("UPDATE users SET name = 'ann2', avatar = x'beef' WHERE id = 1")
    db.execute("DELETE FROM users WHERE id = 2")
    db.execute("INSERT INTO tags VALUES ('green', 3)")
    db.execute("INSERT INTO notes VALUES ('third')")


@pytest.mark.commits
def test_commit_applies_fs_and_db_exactly(project: Project, vault: Vault) -> None:
    live_before = tree_hashes(project.root)
    assert vault.step("main", call("mutate"), mutate).ok
    assert tree_hashes(project.root) == live_before  # nothing leaks before commit (I-09)
    head = vault.branch("main").head
    result = vault.commit("main")
    assert result.outcome == "COMMITTED"
    assert result.new_baseline == head
    assert (project.root / "src" / "app.py").read_text(encoding="utf-8") == "print('v2')\n"
    assert (project.root / "src" / "pkg" / "new.py").exists()
    assert not (project.root / "docs" / "guide.md").exists()
    assert not list(project.root.rglob("*.fvtmp-*"))
    branch_db = vault.workspace() / "data" / "app.db"
    for table in ("users", "tags", "notes", "audit_log", "api_credentials"):
        sql = f"SELECT * FROM {table} ORDER BY 1"  # noqa: S608 - fixed table names
        assert query(project.db_path, sql) == query(branch_db, sql)
    assert vault.branch("main").status == "committed"
    assert vault.services.refs.read_baseline() == head
    types = [e.type for e in project.sink.events]
    assert types[-3:] == ["commit.prepared", "branch.status_changed", "commit.completed"]
    with pytest.raises(BranchStateError):
        vault.step("main", call("after"), lambda ctx: None)


@pytest.mark.commits
def test_commit_from_fork_and_new_baseline(project: Project, vault: Vault) -> None:
    vault.fork("feature")
    vault.step("feature", call("f"), lambda ctx: ctx.write_text("src/feature.py", "F\n"))
    vault.commit("feature")
    assert (project.root / "src" / "feature.py").exists()
    vault.fork("next", "feature")
    assert vault.branch("next").baseline != vault.branch("main").baseline


def test_fs_drift_aborts_with_nothing_applied(project: Project, vault: Vault) -> None:
    assert vault.step("main", call("mutate"), mutate).ok
    (project.root / "src" / "app.py").write_text("print('edited live')\n", encoding="utf-8")
    live_before = tree_hashes(project.root)
    with pytest.raises(DriftDetectedError) as info:
        vault.commit("main")
    assert info.value.context["paths"] == ["src/app.py"]
    assert tree_hashes(project.root) == live_before  # DB and FS both untouched
    journal = vault.services.journal.all()[-1]
    assert journal.state == "ABORTED"
    assert journal.error_code == "FV-COMMIT-001"
    assert "drift.detected" in [e.type for e in project.sink.events]
    assert vault.branch("main").status == "active"
    # the guard fixture expects the original bytes back
    (project.root / "src" / "app.py").write_text("print('hello')\n", encoding="utf-8", newline="\n")


def test_db_drift_aborts_with_nothing_applied(project: Project, vault: Vault) -> None:
    assert vault.step("main", call("mutate"), mutate).ok
    original = project.db_path.read_bytes()
    with contextlib.closing(sqlite3.connect(project.db_path)) as conn:
        conn.execute("UPDATE tags SET weight = 99 WHERE name = 'blue'")
        conn.commit()
    live_before = tree_hashes(project.root)
    with pytest.raises(DriftDetectedError) as info:
        vault.commit("main")
    assert "tags" in info.value.context["tables"]
    assert tree_hashes(project.root) == live_before
    project.db_path.write_bytes(original)


@pytest.mark.commits
def test_untouched_live_changes_are_not_drift(project: Project, vault: Vault) -> None:
    vault.step("main", call("a"), lambda ctx: ctx.write_text("src/app.py", "print('a')\n"))
    (project.root / "README.md").write_text("edited live, untouched by the branch\n")
    vault.commit("main")
    assert (project.root / "README.md").read_text() == "edited live, untouched by the branch\n"


def test_full_drift_check_catches_untouched_changes(tmp_path: Path) -> None:
    policy = BASE_POLICY.replace(
        "require_approval: false", "require_approval: false\n  drift_check: full"
    )
    project = build_project(tmp_path / "p", policy)
    vault = new_vault(project)
    vault.step("main", call("a"), lambda ctx: ctx.write_text("src/app.py", "print('a')\n"))
    (project.root / "README.md").write_text("edited\n")
    with pytest.raises(DriftDetectedError):
        vault.commit("main")


def test_commit_requires_approval_when_configured(tmp_path: Path) -> None:
    project = build_project(
        tmp_path / "p", BASE_POLICY.replace("require_approval: false", "require_approval: true")
    )
    vault = new_vault(project)
    live_before = tree_hashes(project.root)
    with pytest.raises(ApprovalRequiredError):
        vault.commit("main")
    assert tree_hashes(project.root) == live_before


def test_commit_rechecks_current_policy(tmp_path: Path) -> None:
    project = build_project(tmp_path / "p")
    vault = new_vault(project)
    vault.step(
        "main", call("a"), lambda ctx: ctx.db("app").execute("INSERT INTO notes VALUES ('x')")
    )
    stricter = BASE_POLICY.replace(
        "readonly_tables: [audit_log]", "readonly_tables: [audit_log, notes]"
    )
    project.policy = load_policy_text(stricter)
    reopened = project.vault()
    live_before = tree_hashes(project.root)
    with pytest.raises(DbDeniedError):
        reopened.commit("main")
    assert tree_hashes(project.root) == live_before
