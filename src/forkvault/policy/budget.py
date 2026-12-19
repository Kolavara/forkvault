"""Pure budget evaluators (ARCHITECTURE §11). The run ledger itself arrives in Phase 3."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal
from typing import Final

from forkvault.core.errors import BudgetExceededError
from forkvault.policy.schema import BudgetCfg, ModelPrice

USD_QUANTUM: Final = Decimal("0.000001")
_PER_MTOK: Final = Decimal(1_000_000)


@dataclass(frozen=True)
class Spend:
    usd: Decimal = Decimal(0)
    input_tokens: int = 0
    output_tokens: int = 0


def _rate(value: str | None, fallback: str) -> Decimal:
    return Decimal(value if value is not None else fallback)


class BudgetEvaluator:
    def __init__(self, cfg: BudgetCfg) -> None:
        self.cfg = cfg

    def check_steps(self, seq: int) -> None:
        if seq > self.cfg.max_steps:
            raise BudgetExceededError(
                "step budget exhausted",
                context={
                    "rule_id": "budget.max_steps",
                    "cap": "max_steps",
                    "limit": self.cfg.max_steps,
                    "attempted": seq,
                },
            )

    def price_of(self, model: str) -> ModelPrice:
        price = self.cfg.pricing_usd_per_mtok.get(model)
        if price is None:
            raise BudgetExceededError(
                "unknown model price; cost cap cannot be enforced",
                code="FV-BUD-002",
                context={"rule_id": "budget.pricing_usd_per_mtok", "model": model},
            )
        return price

    def cost(
        self, model: str, input_tokens: int, output_tokens: int, cache_read_tokens: int = 0
    ) -> Decimal:
        """USD cost, quantized to 1e-6. Long-context rates apply above the threshold."""
        price = self.price_of(model)
        long_ctx = (
            price.long_context_threshold_tokens is not None
            and input_tokens > price.long_context_threshold_tokens
        )
        in_rate = _rate(price.long_input, price.input) if long_ctx else Decimal(price.input)
        out_rate = _rate(price.long_output, price.output) if long_ctx else Decimal(price.output)
        cache_rate = _rate(price.cache_read, price.input)
        total = (
            Decimal(input_tokens) * in_rate
            + Decimal(output_tokens) * out_rate
            + Decimal(cache_read_tokens) * cache_rate
        ) / _PER_MTOK
        return total.quantize(USD_QUANTUM, rounding=ROUND_CEILING)  # never under-count spend

    def precheck_llm(self, spent: Spend, model: str, est_input: int, max_tokens: int) -> Decimal:
        """Worst case (output = full ``max_tokens``) must fit every cap; returns that cost."""
        worst = self.cost(model, est_input, max_tokens)
        checks = (
            ("max_usd", spent.usd + worst, Decimal(self.cfg.max_usd)),
            ("max_input_tokens", spent.input_tokens + est_input, self.cfg.max_input_tokens),
            ("max_output_tokens", spent.output_tokens + max_tokens, self.cfg.max_output_tokens),
        )
        for cap, attempted, limit in checks:
            if attempted > limit:
                raise BudgetExceededError(
                    "budget cap would be exceeded",
                    context={
                        "rule_id": f"budget.{cap}",
                        "cap": cap,
                        "limit": str(limit),
                        "attempted": str(attempted),
                    },
                )
        return worst
