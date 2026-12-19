"""RelPath normalization and filesystem path safety (§6.1)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError

from forkvault.core.errors import PathEscapeError
from forkvault.core.models import RelPath
from forkvault.core.relpath import normalize_rel_path
from forkvault.fs.paths import check_case_collisions, safe_join, symlink_target_inside


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("a/b.txt", "a/b.txt"),
        ("./a//b/./c", "a/b/c"),
        ("a\\b\\c.py", "a/b/c.py"),
        ("caf\u0065\u0301.txt", "caf\u00e9.txt"),
        ("CONFIG.txt", "CONFIG.txt"),
        ("console/x", "console/x"),
    ],
)
def test_accepts_and_normalizes(raw: str, expected: str) -> None:
    assert normalize_rel_path(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        ".",
        "..",
        "../x",
        "a/../../x",
        "a/..",
        "/etc/passwd",
        "\\\\server\\share\\x",
        "//server/share",
        "\\\\?\\C:\\x",
        "C:/x",
        "c:x",
        "a/b.txt:stream",
        "a/file::$DATA",
        "CON",
        "nul.txt",
        "a/COM1",
        "a/lpt9.log",
        "aux ",
        "trailing.",
        "trailing ",
        "a\x00b",
        "a<b",
        "a|b",
        "q?",
        "star*",
        "x" * 256,
        "/".join(["a"] * 2100),
    ],
)
def test_rejects(raw: str) -> None:
    with pytest.raises(PathEscapeError) as info:
        normalize_rel_path(raw)
    assert info.value.rule_id == "builtin.path_escape"


def test_relpath_type_in_models() -> None:
    class M(BaseModel):
        p: RelPath

    assert M(p="a\\b").p == "a/b"
    with pytest.raises(ValidationError):
        M(p="../x")


def test_safe_join(tmp_path: Path) -> None:
    assert safe_join(tmp_path, "a/b") == tmp_path.resolve() / "a" / "b"
    with pytest.raises(PathEscapeError):
        safe_join(tmp_path, "../x")


@pytest.mark.parametrize(
    ("link", "target", "ok"),
    [
        ("a/link", "b.txt", True),
        ("a/link", "../b.txt", True),
        ("a/b/link", "../../c", True),
        ("link", "../out", False),
        ("a/link", "../../out", False),
        ("a/link", "/etc/passwd", False),
        ("a/link", "C:\\Windows", False),
        ("a/link", "x/./../../y", True),
    ],
)
def test_symlink_targets(link: str, target: str, ok: bool) -> None:
    if ok:
        assert symlink_target_inside(link, target) == target.replace("\\", "/")
    else:
        with pytest.raises(PathEscapeError):
            symlink_target_inside(link, target)


def test_case_collisions() -> None:
    check_case_collisions(["a.txt", "b.txt", "A/x"])
    with pytest.raises(PathEscapeError) as info:
        check_case_collisions(["src/A.txt", "src/a.txt"])
    assert info.value.code == "FV-FS-002"
