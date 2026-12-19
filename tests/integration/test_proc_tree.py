"""No process outlives its step: timed-out and finished commands lose their whole tree (§20)."""

from __future__ import annotations

import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from forkvault.core.vault import Vault
from forkvault.proc import tree as tree_mod
from fvtest import Project, build_p2_project, new_p2_vault

PY = sys.executable

# The child starts a grandchild that appends to a heartbeat file forever, sharing the pipes.
SPAWNER = """
import subprocess, sys, time
beat = ("import sys, time\\nwhile True:\\n"
        "    open(sys.argv[1], 'a').write('x')\\n    time.sleep(0.02)\\n")
subprocess.Popen([sys.executable, "-c", beat, sys.argv[1]])
print("spawned", flush=True)
if sys.argv[2] == "hang":
    time.sleep(120)
"""


@pytest.fixture
def tree_project(tmp_path: Path) -> Project:
    project = build_p2_project(tmp_path / "proj")
    (project.root / "src" / "ops" / "spawner.py").write_text(SPAWNER, encoding="utf-8")
    return project


@pytest.fixture
def tree_vault(tree_project: Project) -> Iterator[Vault]:
    with new_p2_vault(tree_project) as vault:
        yield vault


def _stable(path: Path) -> bool:
    """The heartbeat existed and stopped growing (its writer is dead)."""
    assert path.is_file(), "the grandchild never started"
    before = path.stat().st_size
    time.sleep(0.5)
    return path.stat().st_size == before


def _wait_beat(path: Path) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and not path.is_file():
        time.sleep(0.02)


def test_timeout_kills_the_whole_tree(tree_vault: Vault, tmp_path: Path) -> None:
    beat = tmp_path / "beat-timeout.txt"
    started = time.monotonic()
    result = tree_vault.run(
        "main", [PY, "src/ops/spawner.py", str(beat), "hang"], timeout_seconds=4
    )
    assert time.monotonic() - started < 60  # pipes held by the grandchild did not block us
    assert result.status == "tool_error"
    assert result.value is not None
    assert result.value.timed_out
    assert "spawned" in result.value.text
    assert _stable(beat)


def test_lingering_background_process_is_killed_at_step_end(
    tree_vault: Vault, tmp_path: Path
) -> None:
    beat = tmp_path / "beat-exit.txt"
    original = tree_mod.ProcessTree.kill
    observed: list[bool] = []

    def spy(self: tree_mod.ProcessTree) -> None:
        _wait_beat(beat)  # let the grandchild prove it is alive before the step ends
        observed.append(beat.is_file())
        original(self)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(tree_mod.ProcessTree, "kill", spy)
        result = tree_vault.run("main", [PY, "src/ops/spawner.py", str(beat), "exit"])
    assert result.status == "ok", result.error
    assert observed == [True]
    assert _stable(beat)


@pytest.mark.skipif(sys.platform != "win32", reason="job objects are Windows-only")
def test_windows_fallback_when_job_assignment_is_refused(
    tree_vault: Vault, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    modes: list[str] = []
    original_kill = tree_mod.ProcessTree.kill

    def kill(self: tree_mod.ProcessTree) -> None:
        modes.append(self.mode)
        original_kill(self)

    monkeypatch.setattr(tree_mod._WinJob, "assign", lambda self, process: False)
    monkeypatch.setattr(tree_mod.ProcessTree, "kill", kill)
    beat = tmp_path / "beat-fallback.txt"
    result = tree_vault.run(
        "main", [PY, "src/ops/spawner.py", str(beat), "hang"], timeout_seconds=4
    )
    assert result.value is not None
    assert result.value.timed_out
    assert modes == ["fallback"]
    assert _stable(beat)  # taskkill /T reached the grandchild


@pytest.mark.skipif(sys.platform != "win32", reason="job objects are Windows-only")
def test_windows_unopenable_child_is_reported_not_leaked(
    tree_vault: Vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tree_mod._WinJob, "open_process", lambda self, pid: None)
    result = tree_vault.run("main", [PY, "-c", "print('never runs')"])
    assert result.status == "tool_error"
    assert result.value is not None
    assert result.value.exit_code == 127
    assert b"cannot contain" in result.value.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="process groups are POSIX-only")
def test_posix_group_kill_falls_back_on_permission_error(
    tree_vault: Vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(pid: int, sig: int) -> None:
        raise PermissionError(pid)

    monkeypatch.setattr(tree_mod.os, "killpg", refuse)
    result = tree_vault.run("main", [PY, "-c", "print('ok')"])
    assert result.status == "ok"


def test_popen_options_contain_the_tree() -> None:
    options = tree_mod.popen_options()
    if sys.platform == "win32":
        assert options == {"creationflags": 0x4}
    else:
        assert options == {"start_new_session": True}


@pytest.mark.parametrize("error", [PermissionError, ProcessLookupError])
def test_group_kill_tolerates_dead_groups_and_stays_in_group_mode(
    monkeypatch: pytest.MonkeyPatch, error: type[OSError]
) -> None:
    """Runs on every OS: the POSIX branch with ``killpg`` patched in."""
    calls: list[int] = []

    def killpg(pid: int, sig: int) -> None:
        calls.append(pid)
        raise error(pid)

    class _Proc:
        pid = 4242

        def kill(self) -> None:
            raise ProcessLookupError

    monkeypatch.setattr(tree_mod.sys, "platform", "linux")
    monkeypatch.setattr(tree_mod.os, "killpg", killpg, raising=False)
    monkeypatch.setattr(tree_mod.signal, "SIGKILL", 9, raising=False)
    tree = object.__new__(tree_mod.ProcessTree)
    tree._proc = _Proc()  # type: ignore[assignment]
    tree._job = None
    tree.mode = "group"
    tree.kill()
    tree.kill()
    assert tree.mode == "group"
    assert calls == [4242, 4242]
