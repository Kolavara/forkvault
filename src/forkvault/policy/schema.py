"""``forkvault.yaml`` schema (ARCHITECTURE §9). Unknown keys are errors everywhere."""

from __future__ import annotations

import ipaddress
import re
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    NonNegativeInt,
    PositiveInt,
    model_validator,
)

from forkvault.core.relpath import relpath_validator


def _check_regex(pattern: str) -> str:
    try:
        re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"invalid regular expression: {exc}") from exc
    return pattern


def _check_decimal(value: str) -> str:
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("expected a decimal string") from exc
    if not parsed.is_finite() or parsed < 0:
        raise ValueError("expected a finite, non-negative decimal string")
    return value


Regex = Annotated[str, AfterValidator(_check_regex)]
DecimalStr = Annotated[str, AfterValidator(_check_decimal)]
RelPathStr = Annotated[str, AfterValidator(relpath_validator)]
Globs = tuple[str, ...]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ProjectCfg(_Model):
    root: str = "."
    state_dir: str = ".forkvault"
    include: Globs = ("**",)
    exclude: Globs = (".git/**", ".forkvault/**", ".venv/**", "node_modules/**")


class FilesystemCfg(_Model):
    workspace_strategy: Literal["auto", "reflink", "copy"] = "auto"
    allow_write: Globs = ("**",)
    deny_write: Globs = ()
    deny_read: Globs = ()
    readonly: Globs = ()
    max_file_bytes: PositiveInt = 10_485_760


class CommandRule(_Model):
    pattern: Regex
    reason: str


class CommandEnvCfg(_Model):
    passthrough: tuple[str, ...] = ("PATH",)
    scrub_secrets: bool = True


class CommandsCfg(_Model):
    default: Literal["deny", "allow"] = "deny"
    allow_shell: bool = False
    timeout_seconds: PositiveInt = 300
    allow: tuple[CommandRule, ...] = ()
    deny: tuple[CommandRule, ...] = ()
    require_approval: tuple[CommandRule, ...] = ()
    env: CommandEnvCfg = CommandEnvCfg()


class DatabaseCfg(_Model):
    alias: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")]
    adapter: Literal["sqlite", "postgres"] = "sqlite"
    path: RelPathStr
    allow_ddl: bool = False
    deny_tables: tuple[str, ...] = ()
    readonly_tables: tuple[str, ...] = ()
    max_rows_changed_per_step: PositiveInt = 10_000
    commit_strategy: Literal["rows", "replace"] = "rows"


class ProxyCfg(_Model):
    bind: str = "127.0.0.1"
    port: Annotated[int, Field(ge=0, le=65535)] = 0

    @model_validator(mode="after")
    def _loopback_only(self) -> ProxyCfg:
        if self.bind == "localhost":
            return self
        try:
            loopback = ipaddress.ip_address(self.bind).is_loopback
        except ValueError as exc:
            raise ValueError("proxy.bind must be a loopback address") from exc
        if not loopback:
            raise ValueError("proxy.bind must be a loopback address")
        return self


HttpMethod = Literal["GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"]
MutatingMethod = Literal["POST", "PUT", "PATCH", "DELETE"]


class SyntheticMatch(_Model):
    host: str
    method: HttpMethod | None = None
    path: str = "*"


class SyntheticResponseRule(_Model):
    match: SyntheticMatch
    status: Annotated[int, Field(ge=100, le=599)]
    headers: dict[str, str] = Field(default_factory=dict)
    body: JsonValue = None


class MutatingCfg(_Model):
    methods: tuple[MutatingMethod, ...] = ("POST", "PUT", "PATCH", "DELETE")
    mode: Literal["stage", "deny"] = "stage"
    default_status: Annotated[int, Field(ge=100, le=599)] = 202
    synthetic_responses: tuple[SyntheticResponseRule, ...] = ()


class FlushCfg(_Model):
    stop_on_error: bool = True
    idempotency_header: str = "Idempotency-Key"
    timeout_seconds: PositiveInt = 30


class HttpCfg(_Model):
    proxy: ProxyCfg = ProxyCfg()
    tls_intercept: Literal[False] = False  # HTTPS MITM deferred post-v1 (§17 decision 5)
    default: Literal["deny", "allow"] = "deny"
    allow_hosts: tuple[str, ...] = ()
    deny_hosts: tuple[str, ...] = ()
    opaque_tunnel_hosts: tuple[str, ...] = ()
    read_mode: Literal["passthrough", "record", "replay", "deny"] = "passthrough"
    mutating: MutatingCfg = MutatingCfg()
    flush: FlushCfg = FlushCfg()


class ScanCfg(_Model):
    env: bool = True
    argv: bool = True
    tool_args: bool = True
    http: bool = True
    file_writes: Literal["block", "warn", "off"] = "warn"


class SecretRule(_Model):
    id: str
    pattern: Regex
    severity: Literal["high", "medium"] = "high"


class EntropyCfg(_Model):
    enabled: bool = True
    min_length: PositiveInt = 24
    threshold: Annotated[float, Field(gt=0)] = 4.0


class InjectCfg(_Model):
    header: str
    format: str = "{value}"

    @model_validator(mode="after")
    def _has_placeholder(self) -> InjectCfg:
        if "{value}" not in self.format:
            raise ValueError("inject.format must contain '{value}'")
        return self


class BindingCfg(_Model):
    name: str
    hosts: tuple[str, ...]
    inject: InjectCfg


class SecretsCfg(_Model):
    scan: ScanCfg = ScanCfg()
    sources: Globs = (".env", ".env.*")
    env_name_patterns: tuple[Regex, ...] = ()
    rules: tuple[SecretRule, ...] = ()
    entropy: EntropyCfg = EntropyCfg()
    allowlist: tuple[Regex, ...] = ()
    on_detect: Literal["block", "redact", "warn"] = "block"
    bindings: tuple[BindingCfg, ...] = ()


class ApprovalRule(_Model):
    surface: Literal["fs", "db", "proc", "http"]
    methods: tuple[HttpMethod, ...] | None = None
    ops: tuple[Literal["insert", "update", "delete", "ddl"], ...] | None = None
    pattern: Regex | None = None


class ApprovalsCfg(_Model):
    mode: Literal["interactive", "auto_deny", "auto_approve"] = "interactive"
    timeout_seconds: PositiveInt = 600
    required_for: tuple[ApprovalRule, ...] = ()


class ModelPrice(_Model):
    input: DecimalStr
    output: DecimalStr
    cache_read: DecimalStr | None = None
    long_context_threshold_tokens: PositiveInt | None = None
    long_input: DecimalStr | None = None
    long_output: DecimalStr | None = None


class BudgetCfg(_Model):
    max_steps: PositiveInt = 200
    max_usd: DecimalStr = "5.00"
    max_input_tokens: NonNegativeInt = 2_000_000
    max_output_tokens: NonNegativeInt = 200_000
    max_http_intents: NonNegativeInt = 50
    max_wall_seconds: PositiveInt = 3600
    on_exceed: Literal["halt"] = "halt"
    pricing_usd_per_mtok: dict[str, ModelPrice] = Field(default_factory=dict)


class CommitCfg(_Model):
    require_approval: bool = True
    drift_check: Literal["touched", "full"] = "touched"
    db_lock_during_flush: bool = True


class TelemetryCfg(_Model):
    jsonl: bool = True
    level: Literal["debug", "info", "warn"] = "info"


class Policy(_Model):
    version: Literal[1]
    project: ProjectCfg = ProjectCfg()
    filesystem: FilesystemCfg = FilesystemCfg()
    commands: CommandsCfg = CommandsCfg()
    databases: tuple[DatabaseCfg, ...] = ()
    http: HttpCfg = HttpCfg()
    secrets: SecretsCfg = SecretsCfg()
    approvals: ApprovalsCfg = ApprovalsCfg()
    budget: BudgetCfg = BudgetCfg()
    commit: CommitCfg = CommitCfg()
    telemetry: TelemetryCfg = TelemetryCfg()

    @model_validator(mode="after")
    def _unique_databases(self) -> Policy:
        aliases = [d.alias for d in self.databases]
        paths = [d.path.casefold() for d in self.databases]
        if len(set(aliases)) != len(aliases) or len(set(paths)) != len(paths):
            raise ValueError("database aliases and paths must be unique")
        return self

    def database(self, alias: str) -> DatabaseCfg | None:
        for db in self.databases:
            if db.alias == alias:
                return db
        return None
