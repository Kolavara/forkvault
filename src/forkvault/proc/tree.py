"""Process-tree containment for one spawned command (ARCHITECTURE §20 *Process trees*).

A step is a transaction, so no process may outlive it: after the direct child exits, or when it
times out, every descendant is terminated too. Otherwise a background grandchild could keep
writing to the branch workspace after the checkpoint, or keep the capture pipes open forever.

- **POSIX:** the child starts in a new session (``start_new_session``), so it leads a fresh
  process group; the tree is killed with ``killpg(SIGKILL)``.
- **Windows:** the child starts suspended, is assigned to a fresh Job Object, and only then is
  resumed, so even its first grandchild is inside the job; the tree is killed with
  ``TerminateJobObject``. If the job cannot be created or assigned (restricted tokens, old
  nested-job limits), the fallback is ``taskkill /T /F`` and then a direct kill.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
from typing import Any, Final, Literal

Mode = Literal["job", "group", "fallback"]

_CREATE_SUSPENDED: Final = 0x00000004
_PROCESS_ACCESS: Final = 0x0001 | 0x0100 | 0x0200 | 0x0800  # TERMINATE|SET_QUOTA|SET_INFO|SUSPEND


def popen_options() -> dict[str, Any]:
    """Extra ``Popen`` keyword arguments that make the child's tree containable."""
    if sys.platform == "win32":
        options: dict[str, Any] = {"creationflags": _CREATE_SUSPENDED}
    else:
        options = {"start_new_session": True}
    return options


class _WinJob:
    """Thin ctypes wrapper over the Job Object API (Windows only)."""

    def __init__(self) -> None:
        import ctypes  # noqa: PLC0415 - Windows-only path

        self._ctypes = ctypes
        self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
        self._ntdll = ctypes.WinDLL("ntdll")  # type: ignore[attr-defined,unused-ignore]
        for fn in ("CreateJobObjectW", "OpenProcess"):
            getattr(self._k32, fn).restype = ctypes.c_void_p
        self._k32.AssignProcessToJobObject.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
        self._k32.TerminateJobObject.argtypes = (ctypes.c_void_p, ctypes.c_uint)
        self._k32.TerminateProcess.argtypes = (ctypes.c_void_p, ctypes.c_uint)
        self._k32.CloseHandle.argtypes = (ctypes.c_void_p,)
        self._ntdll.NtResumeProcess.argtypes = (ctypes.c_void_p,)
        self.job: int | None = self._k32.CreateJobObjectW(None, None) or None

    def open_process(self, pid: int) -> int | None:
        handle: int | None = self._k32.OpenProcess(_PROCESS_ACCESS, False, pid) or None
        return handle

    def assign(self, process: int) -> bool:
        return self.job is not None and bool(self._k32.AssignProcessToJobObject(self.job, process))

    def resume(self, process: int) -> bool:
        return int(self._ntdll.NtResumeProcess(process)) == 0

    def terminate_process(self, process: int) -> None:
        self._k32.TerminateProcess(process, 1)

    def terminate(self) -> None:
        if self.job is not None:
            self._k32.TerminateJobObject(self.job, 1)

    def close_handle(self, handle: int) -> None:
        self._k32.CloseHandle(handle)

    def close(self) -> None:
        if self.job is not None:
            self._k32.CloseHandle(self.job)
        self.job = None


class ProcessTree:
    """Owns the descendants of one ``Popen`` child. Call :meth:`kill` at the end of the step."""

    def __init__(self, proc: subprocess.Popen[bytes]) -> None:
        self._proc = proc
        self._job: _WinJob | None = None
        self.mode: Mode = "fallback"
        if sys.platform == "win32":
            self._attach_job()
        else:
            self.mode = "group"

    def _attach_job(self) -> None:
        """Assign the suspended child to a job, then resume it (fallback mode if unassignable)."""
        job = _WinJob()
        handle = job.open_process(self._proc.pid)
        if handle is None:
            job.close()
            self._proc.kill()
            raise OSError("cannot open the suspended child process")
        try:
            if job.assign(handle):
                self._job, self.mode = job, "job"
            if not job.resume(handle):
                job.terminate_process(handle)
                raise OSError("cannot resume the suspended child process")
        finally:
            job.close_handle(handle)
            if self._job is None:
                job.close()

    def kill(self) -> None:
        """Terminate every process in the tree (idempotent; tolerates already-dead trees)."""
        if self.mode == "job" and self._job is not None:
            self._job.terminate()
        elif self.mode == "group":
            self._kill_group()
        else:
            self._kill_fallback()
        with contextlib.suppress(OSError):
            self._proc.kill()

    def _kill_group(self) -> None:
        """``killpg`` the child's session. ``ESRCH``: the group is already gone. ``EPERM``: on
        macOS a group holding only zombies answers EPERM; nothing is left to kill, and the mode
        stays ``group`` (the Windows-only fallback would make later kills no-ops on POSIX)."""
        if sys.platform != "win32":
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self._proc.pid, signal.SIGKILL)

    def _kill_fallback(self) -> None:
        if sys.platform == "win32" and self._proc.poll() is None:
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(self._proc.pid)],  # noqa: S607
                    capture_output=True,
                    timeout=30,
                    check=False,
                )

    def close(self) -> None:
        if self._job is not None:
            self._job.close()
            self._job = None
