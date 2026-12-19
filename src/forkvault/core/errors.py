"""Error hierarchy with stable codes (ARCHITECTURE §15).

Every failure inside ForkVault raises a subclass of :class:`ForkVaultError`. ``code`` is stable
API; ``context`` carries structured, secret-free details (I-10).
"""

from __future__ import annotations

from typing import Any, ClassVar


class ForkVaultError(Exception):
    """Base class. ``default_code`` is overridden per subclass; instances may refine it."""

    default_code: ClassVar[str] = "FV-GEN-000"

    def __init__(
        self, message: str, *, code: str | None = None, context: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code: str = code or self.default_code
        self.context: dict[str, Any] = dict(context or {})

    def to_result(self) -> dict[str, str]:
        """Agent-facing structured form (never a traceback)."""
        return {"forkvault_error": self.code, "reason": self.message}

    def __str__(self) -> str:
        return f"[{self.code}] {self.message}"


class ConfigError(ForkVaultError):
    default_code = "FV-CFG-001"


class PolicyDeniedError(ForkVaultError):
    default_code = "FV-POL-001"

    @property
    def rule_id(self) -> str:
        return str(self.context.get("rule_id", "unknown"))


class PathEscapeError(PolicyDeniedError):
    default_code = "FV-FS-001"


class FsError(ForkVaultError):
    default_code = "FV-FS-005"


class SecretLeakBlockedError(PolicyDeniedError):
    default_code = "FV-SEC-001"


class BudgetExceededError(PolicyDeniedError):
    default_code = "FV-BUD-001"


class ApprovalRequiredError(ForkVaultError):
    default_code = "FV-APR-001"


class ApprovalRejectedError(ForkVaultError):
    default_code = "FV-APR-002"


class ApprovalNotFoundError(ForkVaultError):
    """No pending approval with this id (unknown, already answered, or withdrawn)."""

    default_code = "FV-APR-003"


class DbError(ForkVaultError):
    default_code = "FV-DB-000"


class DbDeniedError(PolicyDeniedError):
    """A database policy violation (authorizer denial, row limit, DDL). Code family FV-DB."""

    default_code = "FV-DB-002"


class EgressError(ForkVaultError):
    default_code = "FV-HTTP-000"


class DriftDetectedError(ForkVaultError):
    default_code = "FV-COMMIT-001"


class CommitPartialError(ForkVaultError):
    default_code = "FV-COMMIT-002"


class CommitFailedError(ForkVaultError):
    default_code = "FV-COMMIT-003"


class IntegrityError(ForkVaultError):
    default_code = "FV-INT-001"


class ObjectMissingError(IntegrityError):
    default_code = "FV-INT-002"


class CanonicalizationError(ForkVaultError):
    default_code = "FV-INT-003"


class ConcurrencyError(ForkVaultError):
    default_code = "FV-BR-000"


class BranchExistsError(ConcurrencyError):
    default_code = "FV-BR-001"


class LockHeldError(ConcurrencyError):
    default_code = "FV-BR-002"


class GenerationMismatchError(ConcurrencyError):
    default_code = "FV-BR-003"


class BranchNotFoundError(ForkVaultError):
    default_code = "FV-BR-004"


class InvalidTargetError(ForkVaultError):
    default_code = "FV-BR-005"


class BranchStateError(ForkVaultError):
    default_code = "FV-BR-006"


class ParallelBranchError(ForkVaultError):
    """One or more branches of a parallel run failed; ``context["failed"]`` maps branch → code."""

    default_code = "FV-BR-007"

    def __init__(
        self, message: str, *, failed: dict[str, ForkVaultError], results: dict[str, object]
    ) -> None:
        codes = {name: exc.code for name, exc in sorted(failed.items())}
        super().__init__(message, context={"failed": codes})
        self.failed = failed
        self.results = results
