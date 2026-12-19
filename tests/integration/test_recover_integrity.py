"""Crash recovery at each journal state, and integrity failures quarantining the branch."""

from __future__ import annotations

import pytest

from forkvault import ActionRequest, ToolContext, Vault
from forkvault.core.errors import BranchStateError, IntegrityError
from forkvault.core.journal import CommitJournal
from forkvault.core.surface import PreparedSurface
from fvtest import Project, query, tree_hashes


def call(name: str) -> ActionRequest:
    return ActionRequest(kind="tool.call", target=name)


def mutate(ctx: ToolContext) -> None:
    ctx.write_text("src/app.py", "print('v2')\n")
    ctx.delete("src/util.py")
    ctx.db("app").execute("INSERT INTO notes VALUES ('third')")


def crash_after_prepare(vault: Vault) -> tuple[CommitJournal, dict[str, PreparedSurface]]:
    """Run PLAN + PREPARE by hand, then 'crash' (drop handles without finalizing)."""
    svc = vault.services
    branch = vault.branch("main")
    base, head = vault.node(branch.baseline), vault.node(branch.head)
    journal = svc.journal.begin(
        CommitJournal(
            commit_id="cmt_crashcrashcrash00",
            branch="main",
            base=branch.baseline,
            head=branch.head,
            surfaces=["fs", "db"],
        )
    )
    prepared = {
        s.name: s.prepare_commit(journal.commit_id, s.root_of(base.state), s.root_of(head.state))
        for s in svc.surfaces
    }
    return journal, prepared


def test_recover_prepared_aborts_and_leaves_live_unchanged(project: Project, vault: Vault) -> None:
    vault.step("main", call("m"), mutate)
    live_before = tree_hashes(project.root, skip=".forkvault")
    _, prepared = crash_after_prepare(vault)
    assert list(project.root.rglob("*.fvtmp-*"))  # temps exist next to targets
    prepared["db"].txns[0].conn.close()  # type: ignore[attr-defined]  # process death ⇒ rollback
    actions = project.vault().recover()
    assert [(a.previous_state, a.outcome) for a in actions] == [("PREPARED", "aborted")]
    assert not list(project.root.rglob("*.fvtmp-*"))
    assert tree_hashes(project.root) == live_before
    assert vault.services.journal.all()[-1].state == "ABORTED"


@pytest.mark.commits
def test_recover_finalizing_redoes_idempotently(project: Project, vault: Vault) -> None:
    vault.step("main", call("m"), mutate)
    journal, prepared = crash_after_prepare(vault)
    vault.services.journal.transition(journal, "FINALIZING")
    vault.services.surface("db").finalize_commit(prepared["db"])  # DB committed, FS not yet
    assert (project.root / "src" / "app.py").read_text(encoding="utf-8") == "print('hello')\n"
    reopened = project.vault()
    actions = reopened.recover()
    assert [(a.previous_state, a.outcome) for a in actions] == [("FINALIZING", "redone")]
    assert (project.root / "src" / "app.py").read_text(encoding="utf-8") == "print('v2')\n"
    assert not (project.root / "src" / "util.py").exists()
    assert query(project.db_path, "SELECT count(*) FROM notes") == [(3,)]
    assert reopened.branch("main").status == "committed"
    assert reopened.recover() == []  # idempotent: nothing left


@pytest.mark.commits
def test_recover_finalizing_with_lost_temps_and_uncommitted_db(
    project: Project, vault: Vault
) -> None:
    vault.step("main", call("m"), mutate)
    journal, prepared = crash_after_prepare(vault)
    vault.services.journal.transition(journal, "FINALIZING")
    vault.services.surface("fs").abort_commit(prepared["fs"])  # temps lost
    prepared["db"].txns[0].conn.close()  # type: ignore[attr-defined]  # DB txn lost
    project.vault().recover()
    assert (project.root / "src" / "app.py").read_text(encoding="utf-8") == "print('v2')\n"
    assert query(project.db_path, "SELECT count(*) FROM notes") == [(3,)]


def test_recover_flushing_marks_partial(project: Project, vault: Vault) -> None:
    svc = vault.services
    branch = vault.branch("main")
    journal = svc.journal.begin(
        CommitJournal(
            commit_id="cmt_flush00000000000", branch="main", base=branch.baseline, head=branch.head
        )
    )
    svc.journal.transition(journal, "FLUSHING")
    actions = vault.recover()
    assert [a.outcome for a in actions] == ["partial"]
    assert svc.journal.read("cmt_flush00000000000").state == "PARTIAL"


def test_corrupted_object_quarantines_branch(project: Project, vault: Vault) -> None:
    result = vault.step("main", call("m"), lambda ctx: ctx.write_text("src/app.py", "v2\n"))
    node = vault.node(result.node_id or "")
    blob_path = None
    for delta in vault.diff(node.parents[0], result.node_id or "")["fs"].fs:
        blob_path = vault.services.store.path_of(delta.after or "")
    assert blob_path is not None
    blob_path.chmod(0o644)
    blob_path.write_bytes(b"tampered")
    with pytest.raises(IntegrityError):
        vault.verify("main")
    assert vault.branch("main").status == "quarantined"
    events = [e for e in project.sink.events if e.type == "integrity.violation"]
    assert events
    assert events[-1].severity == "critical"
    with pytest.raises(BranchStateError):
        vault.step("main", call("after"), lambda ctx: None)
    with pytest.raises(BranchStateError):
        vault.commit("main")


def test_verify_detects_out_of_band_workspace_edit(vault: Vault) -> None:
    (vault.workspace() / "src" / "app.py").write_text("edited outside a step\n", encoding="utf-8")
    report = vault.verify("main")
    assert not report.ok
    assert report.expected.fs_root != report.actual.fs_root
    assert vault.branch("main").status == "active"  # not an integrity failure of the store
