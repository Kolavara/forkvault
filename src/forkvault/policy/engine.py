"""Fail-closed policy evaluation (ARCHITECTURE §9).

Precedence on every surface: ``deny`` > ``require_approval`` > ``allow``/``stage`` > ``default``.
Built-in rules (path escape, budget) are evaluated before user rules and cannot be overridden.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from forkvault.core.errors import PolicyDeniedError
from forkvault.core.models import ActionDigest, Effect, PolicyDecision, Surface
from forkvault.policy.budget import BudgetEvaluator
from forkvault.policy.loader import LoadedPolicy
from forkvault.policy.matchers import (
    GlobList,
    first_regex,
    host_matches,
    is_shell_invocation,
    normalize_argv,
)
from forkvault.policy.schema import CommandRule, DatabaseCfg

DbOp = Literal["read", "write", "ddl", "attach", "transaction", "pragma"]


@dataclass(frozen=True)
class Verdict:
    surface: Surface
    effect: Effect
    rule_id: str
    reason: str

    @property
    def denied(self) -> bool:
        return self.effect == "deny"

    def error(self) -> PolicyDeniedError:
        return PolicyDeniedError(self.reason, context={"rule_id": self.rule_id})


def _allow(surface: Surface, rule_id: str, reason: str) -> Verdict:
    return Verdict(surface, "allow", rule_id, reason)


def _deny(surface: Surface, rule_id: str, reason: str) -> Verdict:
    return Verdict(surface, "deny", rule_id, reason)


class PolicyEngine:
    def __init__(self, loaded: LoadedPolicy) -> None:
        self.loaded = loaded
        self.policy = loaded.policy
        self.digest = loaded.digest
        fs = self.policy.filesystem
        self._allow_write = GlobList(fs.allow_write)
        self._deny_write = GlobList(fs.deny_write, casefold=True)
        self._deny_read = GlobList(fs.deny_read, casefold=True)
        self._readonly = GlobList(fs.readonly, casefold=True)
        self.budget = BudgetEvaluator(self.policy.budget)

    # ------------------------------------------------------------------ filesystem
    def is_readonly(self, path: str) -> bool:
        return self._readonly.matches(path)

    def write(self, path: str) -> Verdict:
        """``path`` must already be a normalized RelPath (escapes are rejected earlier)."""
        if (i := self._deny_write.first_match(path)) is not None:
            return _deny("fs", f"filesystem.deny_write[{i}]", "write to a denied path")
        if (i := self._readonly.first_match(path)) is not None:
            return _deny("fs", f"filesystem.readonly[{i}]", "path is read-only")
        if (i := self._allow_write.first_match(path)) is not None:
            return _allow("fs", f"filesystem.allow_write[{i}]", "path is writable")
        return _deny("fs", "filesystem.allow_write", "path is outside allow_write")

    def read(self, path: str) -> Verdict:
        if (i := self._deny_read.first_match(path)) is not None:
            return _deny("fs", f"filesystem.deny_read[{i}]", "read of a denied path")
        return _allow("fs", "filesystem.default_read", "path is readable")

    def file_size(self, size: int) -> Verdict:
        limit = self.policy.filesystem.max_file_bytes
        if size > limit:
            return _deny("fs", "filesystem.max_file_bytes", f"file exceeds {limit} bytes")
        return _allow("fs", "filesystem.max_file_bytes", "file size within limit")

    # ------------------------------------------------------------------ commands
    def command(self, argv: Sequence[str]) -> Verdict:
        if not argv:
            return _deny("proc", "builtin.empty_argv", "empty argv")
        if not self.policy.commands.allow_shell and is_shell_invocation(argv):
            return _deny("proc", "commands.allow_shell", "shell invocation is not allowed")
        return self._command_rules(normalize_argv(argv))

    def _command_rules(self, text: str) -> Verdict:
        cmds = self.policy.commands
        ordered: tuple[tuple[str, Effect, tuple[CommandRule, ...]], ...] = (
            ("deny", "deny", cmds.deny),
            ("require_approval", "require_approval", cmds.require_approval),
            ("allow", "allow", cmds.allow),
        )
        for key, effect, rules in ordered:
            if (i := first_regex([r.pattern for r in rules], text)) is not None:
                return Verdict("proc", effect, f"commands.{key}[{i}]", rules[i].reason)
        if cmds.default == "allow":
            return _allow("proc", "commands.default", "unmatched command (default: allow)")
        return _deny("proc", "commands.default", "unmatched command (default: deny)")

    # ------------------------------------------------------------------ databases
    def db_access(self, alias: str, table: str | None, op: DbOp) -> Verdict:
        cfg = self.policy.database(alias)
        if cfg is None:
            return _deny("db", "databases", f"undeclared database {alias!r}")
        if op in ("attach", "transaction"):
            return _deny("db", f"builtin.db_{op}", f"{op} statements are managed by ForkVault")
        if op == "ddl":
            effect: Effect = "allow" if cfg.allow_ddl else "deny"
            return Verdict("db", effect, f"databases[{alias}].allow_ddl", f"DDL {effect}")
        return self._table_access(cfg, table or "", op)

    @staticmethod
    def _table_access(cfg: DatabaseCfg, table: str, op: DbOp) -> Verdict:
        prefix = f"databases[{cfg.alias}]"
        folded = table.casefold()
        if folded in {t.casefold() for t in cfg.deny_tables}:
            return _deny("db", f"{prefix}.deny_tables", f"table {table!r} is denied")
        if op == "write" and folded in {t.casefold() for t in cfg.readonly_tables}:
            return _deny("db", f"{prefix}.readonly_tables", f"table {table!r} is read-only")
        return _allow("db", f"{prefix}.default", f"{op} allowed")

    def db_rows(self, alias: str, changed: int) -> Verdict:
        cfg = self.policy.database(alias)
        limit = cfg.max_rows_changed_per_step if cfg is not None else 0
        rule = f"databases[{alias}].max_rows_changed_per_step"
        if changed > limit:
            return _deny("db", rule, f"{changed} rows changed; limit is {limit}")
        return _allow("db", rule, "row change count within limit")

    # ------------------------------------------------------------------ http (Phase 3 users)
    def host(self, host: str) -> Verdict:
        http = self.policy.http
        for i, pattern in enumerate(http.deny_hosts):
            if host_matches(pattern, host):
                return _deny("http", f"http.deny_hosts[{i}]", "host is denied")
        for i, pattern in enumerate(http.allow_hosts):
            if host_matches(pattern, host):
                return _allow("http", f"http.allow_hosts[{i}]", "host is allowed")
        if http.default == "allow":
            return _allow("http", "http.default", "unmatched host (default: allow)")
        return _deny("http", "http.default", "unmatched host (default: deny)")

    # ------------------------------------------------------------------ decisions
    def decision(self, verdict: Verdict, action: ActionDigest) -> PolicyDecision:
        return PolicyDecision(
            surface=verdict.surface,
            action=action.action_id,
            effect=verdict.effect,
            rule_id=verdict.rule_id,
            reason=verdict.reason,
            findings=(),
            policy_digest=self.digest,
        )
