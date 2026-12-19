"""Filesystem surface: path safety, snapshots, materialization, diffs, commit apply."""

from forkvault.fs.selector import build_selector
from forkvault.fs.surface import FsSurface

__all__ = ["FsSurface", "build_selector"]
