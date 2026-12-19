"""Secret Shield: known secrets, encodings, canaries, patterns, entropy, allowlist, rewriting."""

from __future__ import annotations

import base64
import binascii
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from forkvault.core.errors import ConfigError
from forkvault.core.hashing import fingerprint
from forkvault.policy.schema import SecretsCfg
from forkvault.shield.known import load_known, mint_canary, needles, parse_env_file
from forkvault.shield.patterns import shannon_entropy, token_like
from forkvault.shield.scanner import Shield

SECRET = "s3cr3t-VALUE-abcdef123456"
CFG = SecretsCfg(
    env_name_patterns=("(?i)token",),
    allowlist=("sk-ant-TEST-ALLOWED-[A-Z]+",),
    bindings=(),
)


def _shield(tmp_path: Path, cfg: SecretsCfg = CFG, **env: str) -> Shield:
    return Shield(cfg, load_known(tmp_path, cfg, {"API_TOKEN": SECRET, **env}, "run_x"))


def test_parse_env_file_handles_quotes_export_and_comments() -> None:
    text = "# c\nexport A=1\nB='two words'\nC=\"q\"\nbad line\n\nD = spaced \n"
    assert parse_env_file(text) == {"A": "1", "B": "two words", "C": "q", "D": "spaced"}


def test_load_known_from_env_sources_and_bindings(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("DB_PASSWORD=hunter2hunter2\nDEBUG=1\n", encoding="utf-8")
    cfg = SecretsCfg(
        env_name_patterns=("(?i)token",),
        bindings=({"name": "GH", "hosts": ("api.github.com",), "inject": {"header": "A"}},),  # type: ignore[arg-type]
    )
    known = load_known(tmp_path, cfg, {"API_TOKEN": SECRET, "HOME": "/h", "GH": "ghvalue123"}, "r")
    assert sorted(s.name for s in known) == ["API_TOKEN", "DB_PASSWORD", "GH"]  # DEBUG too short
    assert known.get("DB_PASSWORD").source == ".env"  # type: ignore[union-attr]
    assert known.get("GH").source == "binding"  # type: ignore[union-attr]
    assert len(known) == 3
    assert set(known.by_canary()) == {s.canary for s in known}


def test_unreadable_source_fails_closed(tmp_path: Path) -> None:
    (tmp_path / ".env").mkdir()
    (tmp_path / ".env.local").mkdir()
    cfg = SecretsCfg(sources=(".env.lo*",))
    assert len(load_known(tmp_path, cfg, {}, "r")) == 0  # directories are skipped
    target = tmp_path / ".env.real"
    target.write_text("X=abcdefghij\n", encoding="utf-8")
    target.chmod(0o000)
    try:
        cfg = SecretsCfg(sources=(".env.real",))
        if not _readable(target):
            with pytest.raises(ConfigError):
                load_known(tmp_path, cfg, {}, "r")
    finally:
        target.chmod(0o644)


def _readable(path: Path) -> bool:
    try:
        path.read_bytes()
    except OSError:
        return False
    return True


def test_canaries_are_deterministic_per_run_and_name() -> None:
    assert mint_canary("run_a", "X") == mint_canary("run_a", "X")
    assert mint_canary("run_a", "X") != mint_canary("run_b", "X")
    assert mint_canary("run_a", "X").startswith("fvcanary_")
    assert len(mint_canary("run_a", "X")) == len("fvcanary_") + 12


@pytest.mark.parametrize(
    ("text", "encoding"),
    [
        (f"x={SECRET}", "raw"),
        ("auth " + base64.b64encode(f"user:{SECRET}".encode()).decode(), "base64"),
        ("auth " + base64.urlsafe_b64encode(f"ab{SECRET}".encode()).decode(), "base64"),
        (binascii.hexlify(SECRET.encode()).decode().upper(), "hex"),
        (SECRET.replace("-", "%2D"), "url"),
    ],
)
def test_known_secret_found_in_every_encoding(tmp_path: Path, text: str, encoding: str) -> None:
    [hit] = [h for h in _shield(tmp_path).scan_text(text, "loc") if h.kind == "known"]
    assert hit.encoding == encoding
    assert hit.fingerprint == fingerprint(SECRET)
    assert hit.finding().location == "loc"


@settings(max_examples=40, deadline=None)
@given(prefix=st.binary(max_size=5), suffix=st.binary(max_size=5))
def test_base64_alignment_property(prefix: bytes, suffix: bytes) -> None:
    variants = {n for n, e in needles(SECRET) if e == "base64"}
    encoded = base64.b64encode(prefix + SECRET.encode() + suffix).decode()
    assert any(v in encoded for v in variants)


def test_canaries_reported_only_when_asked(tmp_path: Path) -> None:
    shield = _shield(tmp_path)
    canary = shield.known.get("API_TOKEN").canary  # type: ignore[union-attr]
    assert [h.kind for h in shield.scan_text(f"Bearer {canary}", "h")] == ["canary"]
    assert shield.scan_text(f"Bearer {canary}", "h", canaries=False) == []
    b64 = base64.b64encode(canary.encode()).decode()
    assert [h.encoding for h in shield.scan_text(b64, "h")] == ["base64"]


def test_patterns_allowlist_and_entropy(tmp_path: Path) -> None:
    shield = _shield(tmp_path)
    aws = "AKIA" + "ABCDEFGHIJKLMNOP"
    rules = {h.rule_id for h in shield.scan_text(f"key {aws}", "x")}
    assert rules == {"builtin.aws_access_key_id"}
    assert shield.scan_text("sk-ant-TEST-ALLOWED-ABCDEFGHIJKLMNOPQRSTU", "x") == []
    assert [h.kind for h in shield.scan_text("api_key=Zx9Qm2Lw8Rt5Yp3Vn7Kb1Hc4", "x")] == [
        "entropy"
    ]
    assert shield.scan_text("content-type: application/x-www-form-urlencoded", "x") == []
    assert token_like("a1")
    assert not token_like("abc")
    assert not token_like("123")
    assert shannon_entropy("aaaa") == 0
    user_rule = SecretsCfg(rules=({"id": "corp", "pattern": "CORP-[0-9]{6}"},))  # type: ignore[arg-type]
    corp = Shield(user_rule, load_known(tmp_path, user_rule, {}, "r"))
    assert [h.rule_id for h in corp.scan_text("CORP-123456", "x")] == ["secrets.rules[0]"]


def test_entropy_can_be_disabled(tmp_path: Path) -> None:
    cfg = SecretsCfg(entropy={"enabled": False})  # type: ignore[arg-type]
    assert (
        Shield(cfg, load_known(tmp_path, cfg, {}, "r")).scan_text("k=Zx9Qm2Lw8Rt5Yp3Vn7Kb1Hc4", "x")
        == []
    )


def test_redact_placeholders_and_inject(tmp_path: Path) -> None:
    shield = _shield(tmp_path)
    canary = shield.known.get("API_TOKEN").canary  # type: ignore[union-attr]
    assert shield.redact(f"t={SECRET}") == f"t={fingerprint(SECRET)}"
    redacted = shield.redact_args({"a": [SECRET, 1], "b": {"c": SECRET}})
    assert SECRET not in repr(redacted)
    stored = shield.to_placeholders(f"Bearer {canary}", {"API_TOKEN"})
    assert stored == "Bearer {{fv:secret:API_TOKEN}}"
    assert shield.to_placeholders(f"Bearer {canary}", set()) == f"Bearer {canary}"
    assert shield.inject(stored, {"API_TOKEN"}) == f"Bearer {SECRET}"
    assert Shield.placeholders_in(stored) == {"API_TOKEN"}


def test_scan_action_by_kind_and_scan_file(tmp_path: Path) -> None:
    shield = _shield(tmp_path)
    assert shield.scan_action("proc.exec", {"argv": ["x", SECRET]})[0].location == "argv[1]"
    assert shield.scan_action("http.request", {"url": SECRET})[0].location == "http.request"
    assert shield.scan_action("tool.call", {"args": [SECRET]})[0].location == "tool_args"
    assert shield.scan_file("a.txt", SECRET.encode())[0].location == "file:a.txt"
    off = SecretsCfg(scan={"argv": False, "tool_args": False, "http": False})  # type: ignore[arg-type]
    quiet = Shield(off, load_known(tmp_path, CFG, {"API_TOKEN": SECRET}, "r"))
    assert quiet.scan_action("proc.exec", {"argv": [SECRET]}) == ()
    assert quiet.scan_action("tool.call", {"args": [SECRET]}) == ()
