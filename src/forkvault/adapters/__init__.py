"""Protocol-agnostic integration adapters (ARCHITECTURE §13, §20).

``forkvault.adapters.mcp`` is optional and is not imported here (it imports ``mcp`` lazily).
"""

from forkvault.adapters.session import (
    ForkVaultSession,
    VaultTool,
    agent_result,
    current_session,
    vault_tool,
)
from forkvault.core.context import ToolContext
from forkvault.core.lifecycle import ActionRequest, StepResult

__all__ = [
    "ActionRequest",
    "ForkVaultSession",
    "StepResult",
    "ToolContext",
    "VaultTool",
    "agent_result",
    "current_session",
    "vault_tool",
]
