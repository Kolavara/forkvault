"""Policy loading (fail closed) and evaluation precedence (§9)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from forkvault.core.errors import BudgetExceededError, ConfigError
from forkvault.policy import PolicyEngine, Spend, load_policy, load_policy_text
from forkvault.policy.matchers import host_matches, is_shell_invocation, normalize_argv

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def sample() -> PolicyEngine:
    return PolicyEngine(load_policy(REPO_ROOT / "forkvault.yaml"))


def test_sample_policy_loads_and_digest_is_stable(sample: PolicyEngine) -> None:
    again = load_policy(REPO_ROOT / "forkvault.yaml")
    assert again.digest == sample.digest
    assert sample.policy.commands.default == "deny"
    assert sample.policy.commit.drift_check == "touched"
    assert sample.policy.http.tls_intercept is False
    assert sample.policy.database("app") is not None


@pytest.mark.parametrize(
    "text",
    [
        "version: 1\nunknown: 1\n",
        "version: 1\nfilesystem: {allow_writes: []}\n",
        "version: 2\n",
        "filesystem: {}\n",
        "version: 1\ncommands: {allow: [{pattern: '([', reason: bad}]}\n",
        "version: 1\nsecrets: {rules: [{id: x, pattern: '(?P<', severity: high}]}\n",
        "version: 1\nsecrets: {allowlist: ['[z-a]']}\n",
        "version: 1\nhttp: {proxy: {bind: 0.0.0.0}}\n",
        "version: 1\nhttp: {tls_intercept: true}\n",
        "version: 1\nbudget: {max_usd: 5.0}\n",
        "version: 1\nbudget: {max_usd: '-1'}\n",
        "version: 1\nbudget: {max_steps: 0}\n",
        "version: 1\ndatabases: [{alias: a, path: ../x.db}]\n",
        "version: 1\ndatabases: [{alias: a, path: x.db}, {alias: a, path: y.db}]\n",
        "version: 1\nsecrets: {bindings: [{name: X, hosts: [h], inject: {header: A, format: x}}]}",
        "version: 1\nversion: 1\n",
        "- just\n- a list\n",
        "version: [1\n",
    ],
)
def test_bad_policies_are_config_errors(text: str) -> None:
    with pytest.raises(ConfigError):
        load_policy_text(text)


def test_missing_policy_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_policy(tmp_path / "missing.yaml")


def test_write_precedence(sample: PolicyEngine) -> None:
    assert sample.write("src/app.py").effect == "allow"
    assert sample.write("README.md").rule_id.startswith("filesystem.allow_write[")
    denied = sample.write(".github/workflows/ci.yml")
    assert denied.denied
    assert denied.rule_id == "filesystem.deny_write[1]"
    assert sample.write("FORKVAULT.YAML").denied  # deny lists are case-insensitive
    assert sample.write("vendor/x.py").rule_id == "filesystem.readonly[0]"
    assert sample.write("random/file.txt").rule_id == "filesystem.allow_write"
    assert sample.read(".env.local").denied
    assert not sample.read("src/a.py").denied
    assert sample.file_size(10_485_761).denied
    assert not sample.file_size(10).denied


@pytest.mark.parametrize(
    ("argv", "effect", "rule"),
    [
        (["python", "-m", "pytest", "-q"], "allow", "commands.allow[0]"),
        (["C:\\Python\\python.exe", "-m", "pytest"], "allow", "commands.allow[0]"),
        (["git", "status"], "allow", "commands.allow[2]"),
        (["git", "push", "origin"], "deny", "commands.deny[3]"),
        (["git", "commit", "-m", "x"], "require_approval", "commands.require_approval[0]"),
        (["pip", "install", "requests"], "require_approval", "commands.require_approval[1]"),
        (["curl", "https://x"], "deny", "commands.deny[1]"),
        (["sh", "-c", "pytest"], "deny", "commands.allow_shell"),
        (["cmd.exe", "/C", "dir"], "deny", "commands.allow_shell"),
        (["powershell", "-Command", "ls"], "deny", "commands.allow_shell"),
        (["make"], "deny", "commands.default"),
        ([], "deny", "builtin.empty_argv"),
    ],
)
def test_commands(sample: PolicyEngine, argv: list[str], effect: str, rule: str) -> None:
    verdict = sample.command(argv)
    assert (verdict.effect, verdict.rule_id) == (effect, rule)


def test_command_default_allow() -> None:
    engine = PolicyEngine(load_policy_text("version: 1\ncommands: {default: allow}\n"))
    assert engine.command(["make"]).effect == "allow"


def test_matchers() -> None:
    assert normalize_argv(["/usr/bin/python3", "-V"]) == "python3 -V"
    assert normalize_argv(["C:\\x\\Tool.CMD"]) == "Tool"
    assert normalize_argv([]) == ""
    assert is_shell_invocation(["bash", "-c", "x"])
    assert not is_shell_invocation(["bash", "x.sh"])
    assert not is_shell_invocation([])
    assert host_matches("*.example.org", "a.example.org")
    assert not host_matches("*.example.org", "example.org")
    assert host_matches("API.example.com.", "api.example.com")


def test_db_access(sample: PolicyEngine) -> None:
    assert sample.db_access("app", "api_credentials", "read").denied
    assert sample.db_access("app", "API_CREDENTIALS", "write").denied
    assert sample.db_access("app", "audit_log", "write").rule_id == "databases[app].readonly_tables"
    assert not sample.db_access("app", "audit_log", "read").denied
    assert sample.db_access("app", None, "ddl").denied
    assert sample.db_access("app", None, "attach").denied
    assert sample.db_access("nope", "t", "read").denied
    assert sample.db_rows("app", 10_001).denied
    assert not sample.db_rows("app", 10_000).denied


def test_hosts(sample: PolicyEngine) -> None:
    assert sample.host("api.github.com").effect == "allow"
    assert sample.host("x.ngrok.io").rule_id == "http.deny_hosts[0]"
    assert sample.host("unknown.example").rule_id == "http.default"
    permissive = PolicyEngine(load_policy_text("version: 1\nhttp: {default: allow}\n"))
    assert permissive.host("anything").effect == "allow"


def test_budget(sample: PolicyEngine) -> None:
    budget = sample.budget
    budget.check_steps(200)
    with pytest.raises(BudgetExceededError):
        budget.check_steps(201)
    assert budget.cost("claude-opus-5-5", 1_000_000, 0) == Decimal("4.000000")
    assert budget.cost("claude-opus-5-5", 0, 0, cache_read_tokens=1_000_000) == Decimal("0.2")
    assert budget.cost("claude-haiku-5-5", 100_001, 1_000_000) == Decimal(
        "2.550001"
    )  # rounds up (fail closed)
    with pytest.raises(BudgetExceededError) as unknown:
        budget.cost("gpt-x", 1, 1)
    assert unknown.value.code == "FV-BUD-002"
    worst = budget.precheck_llm(Spend(), "claude-sonnet-5-5", 1000, 1000)
    assert worst == Decimal("0.012")
    with pytest.raises(BudgetExceededError) as over:
        budget.precheck_llm(Spend(usd=Decimal("4.999")), "claude-sonnet-5-5", 1000, 1000)
    assert over.value.context["cap"] == "max_usd"
    with pytest.raises(BudgetExceededError):
        budget.precheck_llm(Spend(output_tokens=199_500), "claude-sonnet-5-5", 1, 1000)
