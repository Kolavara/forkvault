"""Fail-closed policy evaluation (ARCHITECTURE §9).

Precedence on every surface: ``deny`` > ``require_approval`` > ``allow``/``stage`` > ``default``.
Built-in rules (path escape, budget) are evaluated before user rules and cannot be overridden.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from forkvault.core.errors import PolicyDeniedError
from forkvault.core.models import ActionDigest, Effect, PolicyDecision, SecretFinding, Surface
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
READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_WRITE_OPS = frozenset({"insert", "update", "delete"})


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
                if effect == "allow" and (approval := self._proc_approval(text)) is not None:
                    return approval
                return Verdict("proc", effect, f"commands.{key}[{i}]", rules[i].reason)
        if cmds.default == "allow":
            if (approval := self._proc_approval(text)) is not None:
                return approval
            return _allow("proc", "commands.default", "unmatched command (default: allow)")
        return _deny("proc", "commands.default", "unmatched command (default: deny)")

    def _proc_approval(self, text: str) -> Verdict | None:
        for i, rule in enumerate(self.policy.approvals.required_for):
            if (
                rule.surface == "proc"
                and rule.pattern is not None
                and re.search(rule.pattern, text)
            ):
                rule_id = f"approvals.required_for[{i}]"
                return Verdict("proc", "require_approval", rule_id, "command requires approval")
        return None

    # ------------------------------------------------------------------ databases
    def db_access(self, alias: str, table: str | None, op: DbOp) -> Verdict:
        cfg = self.policy.database(alias)
        if cfg is None:
            return _deny("db", "databases", f"undeclared database {alias!r}")
        if op in ("attach", "transaction"):
            return _deny("db", f"builtin.db_{op}", f"{op} statements are managed by ForkVault")
        if (approval := self._db_approval(op)) is not None:
            return approval
        if op == "ddl":
            effect: Effect = "allow" if cfg.allow_ddl else "deny"
            return Verdict("db", effect, f"databases[{alias}].allow_ddl", f"DDL {effect}")
        return self._table_access(cfg, table or "", op)

    def _db_approval(self, op: DbOp) -> Verdict | None:
        """In-step SQL cannot pause for a human, so an approval rule denies (fail closed)."""
        if op not in ("ddl", "write"):
            return None
        for i, rule in enumerate(self.policy.approvals.required_for):
            if rule.surface != "db":
                continue
            ops = set(rule.ops) if rule.ops is not None else {"ddl", *_WRITE_OPS}
            if (op == "ddl" and "ddl" in ops) or (op == "write" and ops & _WRITE_OPS):
                reason = f"database {op} requires approval, which in-step SQL cannot obtain"
                return _deny("db", f"approvals.required_for[{i}]", reason)
        return None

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

    # ------------------------------------------------------------------ http
    def http_request(self, host: str, method: str) -> Verdict:
        """Host gate, then method class: reads per ``read_mode``; mutations staged (§6.3)."""
        verdict = self.host(host)
        if verdict.denied:
            return verdict
        method = method.upper()
        http = self.policy.http
        if method in READ_METHODS:
            return self._http_read()
        if method not in http.mutating.methods:
            return _deny("http", "http.mutating.methods", f"method {method} is not allowed")
        if http.mutating.mode == "deny":
            return _deny("http", "http.mutating.mode", "mutating requests are denied")
        for i, rule in enumerate(self.policy.approvals.required_for):
            if rule.surface == "http" and (rule.methods is None or method in rule.methods):
                rule_id = f"approvals.required_for[{i}]"
                return Verdict("http", "require_approval", rule_id, f"{method} requires approval")
        return Verdict("http", "stage", "http.mutating.mode", "mutating request is staged")

    def _http_read(self) -> Verdict:
        mode = self.policy.http.read_mode
        if mode == "deny":
            return _deny("http", "http.read_mode", "reads are denied (read_mode: deny)")
        return _allow("http", "http.read_mode", f"read ({mode})")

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
    def decision(
        self,
        verdict: Verdict,
        action: ActionDigest,
        findings: tuple[SecretFinding, ...] = (),
    ) -> PolicyDecision:
        return PolicyDecision(
            surface=verdict.surface,
            action=action.action_id,
            effect=verdict.effect,
            rule_id=verdict.rule_id,
            reason=verdict.reason,
            findings=findings,
            policy_digest=self.digest,
        )
