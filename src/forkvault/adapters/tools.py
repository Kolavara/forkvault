"""In-process tool adapter (ARCHITECTURE §13): ``@vault.tool`` and ``ToolContext``."""

from forkvault.core.context import ToolContext
from forkvault.core.lifecycle import ActionRequest, StepResult

__all__ = ["ActionRequest", "StepResult", "ToolContext"]
