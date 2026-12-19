"""Copy-on-write clones: Linux ``FICLONE`` ioctl, macOS ``clonefile``; elsewhere unsupported.

``try_reflink`` returns ``False`` when cloning is unavailable for this file system, so callers
fall back to a plain copy (the ladder in ARCHITECTURE §6.1). Windows ReFS block cloning is future
work.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Final

_FICLONE: Final = 0x40049409

if sys.platform == "linux":
    import fcntl

    def try_reflink(src: Path, dst: Path) -> bool:
        """Clone ``src`` to a not-yet-existing ``dst``. ``False`` means: copy instead."""
        with src.open("rb") as fin:
            fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            try:
                fcntl.ioctl(fd, _FICLONE, fin.fileno())
            except OSError:
                os.close(fd)
                dst.unlink()
                return False
            os.close(fd)
        return True

elif sys.platform == "darwin":
    import ctypes
    import ctypes.util

    def try_reflink(src: Path, dst: Path) -> bool:
        """Clone ``src`` to a not-yet-existing ``dst``. ``False`` means: copy instead."""
        libc_name = ctypes.util.find_library("c")
        if libc_name is None:
            return False
        clonefile = getattr(ctypes.CDLL(libc_name, use_errno=True), "clonefile", None)
        if clonefile is None:
            return False
        return bool(clonefile(os.fsencode(src), os.fsencode(dst), ctypes.c_int(0)) == 0)

else:

    def try_reflink(src: Path, dst: Path) -> bool:  # noqa: ARG001 - same signature on all OSes
        """No portable clone primitive on this platform: always copy."""
        return False
