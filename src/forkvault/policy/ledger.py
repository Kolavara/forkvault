"""Per-run budget ledger (ARCHITECTURE §11): spend tracking on top of the pure evaluator.

Pre-check charges the worst case (output = full ``max_tokens``) before an ``llm.call``;
reconcile charges actual usage priced by the model the response reports. Steps and wall time
are checked at START, staged intents at gate time. All money is ``Decimal``.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from pydantic import JsonValue

from forkvault.core.clock import Clock
from forkvault.core.errors import BudgetExceededError
from forkvault.core.fsutil import atomic_write_bytes
from forkvault.policy.budget import BudgetEvaluator, Spend


def _exceeded(cap: str, limit: object, attempted: object, message: str) -> BudgetExceededError:
    return BudgetExceededError(
        message,
        context={
            "rule_id": f"budget.{cap}",
            "cap": cap,
            "limit": str(limit),
            "attempted": str(attempted),
        },
    )


@dataclass(frozen=True)
class Charge:
    model: str
    usd: Decimal
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    priced: bool  # False ⇒ unknown model; the worst-case pre-check amount was charged


class RunLedger:
    def __init__(self, evaluator: BudgetEvaluator, clock: Clock, path: Path | None) -> None:
        self.evaluator = evaluator
        self._clock = clock
        self._path = path
        self._started: datetime = clock.now()
        self._lock = threading.RLock()
        self.spent = Spend()
        self.steps = 0
        self.intents = 0

    # ------------------------------------------------------------------ checks
    def check_start(self, seq: int) -> None:
        """START: step count (lineage depth) and wall time."""
        self.evaluator.check_steps(seq)
        elapsed = (self._clock.now() - self._started).total_seconds()
        limit = self.evaluator.cfg.max_wall_seconds
        if elapsed > limit:
            raise _exceeded("max_wall_seconds", limit, int(elapsed), "wall-time budget exhausted")

    def precheck_llm(self, model: str, est_input_tokens: int, max_tokens: int) -> Decimal:
        with self._lock:
            return self.evaluator.precheck_llm(self.spent, model, est_input_tokens, max_tokens)

    def check_intents(self, total: int) -> None:
        """``total`` = intents in the lineage including the one being staged."""
        limit = self.evaluator.cfg.max_http_intents
        if total > limit:
            raise _exceeded("max_http_intents", limit, total, "staged HTTP intent budget exhausted")

    # ------------------------------------------------------------------ accounting
    def reconcile(self, model: str, usage: tuple[int, int, int], worst_case: Decimal) -> Charge:
        """Charge actual usage at the reported model's price; unknown model ⇒ the worst case."""
        input_tokens, output_tokens, cache_read = usage
        try:
            usd = self.evaluator.cost(model, input_tokens, output_tokens, cache_read)
            priced = True
        except BudgetExceededError:
            usd, priced = worst_case, False
        with self._lock:
            self.spent = replace(
                self.spent,
                usd=self.spent.usd + usd,
                input_tokens=self.spent.input_tokens + input_tokens,
                output_tokens=self.spent.output_tokens + output_tokens,
            )
        return Charge(model, usd, input_tokens, output_tokens, cache_read, priced)

    def over_cap(self) -> BudgetExceededError | None:
        """After reconcile: actual spend above a cap (e.g. a pricier fallback model) ⇒ halt."""
        cfg = self.evaluator.cfg
        checks = (
            ("max_usd", self.spent.usd, Decimal(cfg.max_usd)),
            ("max_input_tokens", self.spent.input_tokens, cfg.max_input_tokens),
            ("max_output_tokens", self.spent.output_tokens, cfg.max_output_tokens),
        )
        for cap, spent, limit in checks:
            if spent > limit:
                return _exceeded(cap, limit, spent, "budget cap exceeded by actual usage")
        return None

    def record_step(self, intents_added: int) -> None:
        with self._lock:
            self.steps += 1
            self.intents += intents_added
            self._save()

    def snapshot(self) -> dict[str, JsonValue]:
        cfg = self.evaluator.cfg
        spent: dict[str, JsonValue] = {
            "usd": str(self.spent.usd),
            "input_tokens": self.spent.input_tokens,
            "output_tokens": self.spent.output_tokens,
            "steps": self.steps,
            "intents": self.intents,
        }
        remaining: dict[str, JsonValue] = {
            "usd": str(max(Decimal(cfg.max_usd) - self.spent.usd, Decimal(0))),
            "input_tokens": max(cfg.max_input_tokens - self.spent.input_tokens, 0),
            "output_tokens": max(cfg.max_output_tokens - self.spent.output_tokens, 0),
        }
        return {"spent": spent, "remaining": remaining}

    def _save(self) -> None:
        if self._path is None:
            return
        data = json.dumps(self.snapshot(), sort_keys=True, indent=2).encode("utf-8")
        atomic_write_bytes(self._path, data)
