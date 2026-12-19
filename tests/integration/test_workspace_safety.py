"""I-12 on every strategy, path-escape rejection, symlinks, and case collisions."""

from __future__ import annotations

import stat
import sys
from pathlib import Path

import pytest

from forkvault import ActionRequest, ToolContext, Vault
from forkvault.core.errors import CommitFailedError, ConfigError, FsError, PathEscapeError
from forkvault.core.surface import PreparedSurface
from forkvault.policy import load_policy_text
from fvtest import BASE_POLICY, build_project, new_vault


def call(name: str) -> ActionRequest:
    return ActionRequest(kind="tool.call", target=name)


def can_symlink(tmp_path: Path) -> bool:
    try:
        (tmp_path / "probe-link").symlink_to("probe-target")
    except OSError:
        return False
    return True


def cas_inodes(vault: Vault) -> set[tuple[int, int]]:
    objects = vault.services.layout.objects / "sha256"
    return {(p.stat().st_dev, p.stat().st_ino) for p in objects.rglob("*") if p.is_file()}


def assert_i12(vault: Vault, branch: str = "main") -> int:
    """No writable workspace file shares an inode with a CAS object. Returns #hardlinks seen."""
    inodes = cas_inodes(vault)
    shared = 0
    for path in vault.workspace(branch).rglob("*"):
        if not path.is_file() or path.is_symlink():
            continue
        st = path.stat()
        if (st.st_dev, st.st_ino) in inodes:
            shared += 1
            assert not st.st_mode & stat.S_IWUSR, f"writable file shares a CAS inode: {path}"
    return shared


@pytest.mark.parametrize("strategy", ["auto", "copy"])
def test_i12_holds_for_strategy(tmp_path: Path, strategy: str) -> None:
    policy = BASE_POLICY.replace("filesystem:", f"filesystem:\n  workspace_strategy: {strategy}")
    vault = new_vault(build_project(tmp_path / "p", policy))
    shared = assert_i12(vault)
    lib = vault.workspace() / "vendor" / "lib.txt"
    if strategy == "auto":
        assert shared == 1
        assert lib.stat().st_nlink > 1
    else:
        assert shared == 0
    vault.step("main", call("w"), lambda ctx: ctx.write_text("src/app.py", "edited\n"))
    vault.fork("other")
    assert assert_i12(vault) == assert_i12(vault, "other")


def test_readonly_hardlink_cannot_corrupt_cas(tmp_path: Path) -> None:
    vault = new_vault(build_project(tmp_path / "p"))
    lib = vault.workspace() / "vendor" / "lib.txt"
    with pytest.raises(PermissionError):
        lib.write_text("overwrite", encoding="utf-8")
    result = vault.step("main", call("w"), lambda ctx: ctx.write_text("vendor/lib.txt", "x"))
    assert result.status == "denied"
    assert vault.verify().ok


def test_rollback_and_discard_keep_cas_objects_readonly(tmp_path: Path) -> None:
    vault = new_vault(build_project(tmp_path / "p"))
    root = vault.branch("main").head
    vault.step("main", call("w"), lambda ctx: ctx.write_text("src/app.py", "edited\n"))
    vault.rollback("main", root)
    blobs = [p for p in (vault.services.layout.objects / "sha256").rglob("*") if p.is_file()]
    assert blobs
    for blob in blobs:
        assert not blob.stat().st_mode & stat.S_IWUSR


@pytest.mark.skipif(sys.platform in ("linux", "darwin"), reason="clone may be supported")
def test_reflink_strategy_fails_closed_without_cow(tmp_path: Path) -> None:
    policy = BASE_POLICY.replace("filesystem:", "filesystem:\n  workspace_strategy: reflink")
    with pytest.raises(FsError) as info:
        new_vault(build_project(tmp_path / "p", policy))
    assert info.value.code == "FV-FS-007"


@pytest.mark.parametrize(
    "rel",
    [
        "../outside.txt",
        "/etc/passwd",
        "C:/Windows/x",
        "//server/share/x",
        "src/a.txt:stream",
        "src/CON",
        "src/nul.txt",
        "src/trailing.",
        "src/a/../../x",
    ],
)
def test_ctx_rejects_escapes(vault: Vault, rel: str) -> None:
    result = vault.step("main", call("escape"), lambda ctx: ctx.write_text(rel, "x"))
    assert result.status == "denied"
    assert result.error is not None
    assert result.error["forkvault_error"].startswith("FV-FS")


def test_symlinked_dir_escape_rejected(tmp_path: Path) -> None:
    if not can_symlink(tmp_path):
        pytest.skip("symlinks need privileges on this platform")
    outside = tmp_path / "outside"
    outside.mkdir()
    vault = new_vault(build_project(tmp_path / "p"))
    (vault.workspace() / "src" / "out").symlink_to(outside, target_is_directory=True)
    result = vault.step("main", call("w"), lambda ctx: ctx.write_text("src/out/x.txt", "x"))
    assert result.status == "denied"
    assert not (outside / "x.txt").exists()


def test_symlink_pointing_outside_root_rejected_at_init(tmp_path: Path) -> None:
    if not can_symlink(tmp_path):
        pytest.skip("symlinks need privileges on this platform")
    project = build_project(tmp_path / "p")
    (project.root / "src" / "evil").symlink_to("../../outside")
    with pytest.raises(PathEscapeError):
        new_vault(project)


def test_symlink_inside_root_roundtrips(tmp_path: Path) -> None:
    if not can_symlink(tmp_path):
        pytest.skip("symlinks need privileges on this platform")
    project = build_project(tmp_path / "p")
    (project.root / "src" / "alias.py").symlink_to("app.py")
    vault = new_vault(project)
    link = vault.workspace() / "src" / "alias.py"
    assert link.is_symlink()
    assert str(link.readlink()) == "app.py"
    assert vault.verify().ok


def test_case_collision_rejected(tmp_path: Path) -> None:
    project = build_project(tmp_path / "p")
    probe = project.root / "src" / "CaseProbe.txt"
    probe.write_text("a", encoding="utf-8")
    if (project.root / "src" / "caseprobe.txt").exists():
        vault = new_vault(project)

        def tool(ctx: ToolContext) -> None:
            ctx.write_text("src/caseprobe.txt", "b")  # same file on case-insensitive volumes

        assert vault.step("main", call("case"), tool).ok
        return
    (project.root / "src" / "caseprobe.txt").write_text("b", encoding="utf-8")
    with pytest.raises(PathEscapeError) as info:
        new_vault(project)
    assert info.value.code == "FV-FS-002"


def test_unknown_policy_key_is_config_error() -> None:
    with pytest.raises(ConfigError):
        load_policy_text("version: 1\nfilesystem: {allow_writes: []}\n")


def test_discard_removes_workspace_and_keeps_cas_readonly(tmp_path: Path) -> None:
    vault = new_vault(build_project(tmp_path / "p"))
    for surface in vault.services.surfaces:
        surface.discard("main")
    leftovers = [p for p in vault.workspace().rglob("*") if p.is_file()]
    assert leftovers == []
    blobs = [p for p in (vault.services.layout.objects / "sha256").rglob("*") if p.is_file()]
    assert all(not b.stat().st_mode & stat.S_IWUSR for b in blobs)


def test_prepared_handles_are_surface_specific(vault: Vault) -> None:
    for surface in vault.services.surfaces:
        other = "db" if surface.name == "fs" else "fs"
        with pytest.raises(CommitFailedError):
            surface.finalize_commit(PreparedSurface(surface=other, commit_id="cmt_x"))
