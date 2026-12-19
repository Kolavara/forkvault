"""Post-STAGE secret scan of staged file writes (``secrets.scan.file_writes``, ARCHITECTURE §10).

``warn`` (default) reports findings; ``block`` denies the step (the workspace is reverted).
Canaries are not findings here: a process writing its own placeholder to disk is expected.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from forkvault.core.errors import SecretLeakBlockedError
from forkvault.core.hashing import TAG_DELTASET
from forkvault.core.intercept import EmitFn, emit_secret
from forkvault.core.models import DeltaSet

if TYPE_CHECKING:
    from forkvault.core.services import Services


def scan_file_writes(svc: Services, deltaset_id: str, emit: EmitFn) -> None:
    mode = svc.engine.policy.secrets.scan.file_writes
    if svc.scanner is None or mode == "off":
        return
    deltas = svc.store.get_model(deltaset_id, TAG_DELTASET, DeltaSet).fs
    blocked = mode == "block"
    for delta in deltas:
        if delta.op not in ("add", "modify") or delta.after is None or delta.kind != "file":
            continue
        findings = svc.scanner.scan_file(delta.path, svc.store.get_blob(delta.after))
        for finding in findings:
            emit_secret(emit, "fs", finding, blocked)
        if findings and blocked:
            raise SecretLeakBlockedError(
                f"secret written to {delta.path} ({findings[0].fingerprint})",
                context={"rule_id": findings[0].rule_id, "path": delta.path},
            )
