import type { BudgetLedger, FvEvent } from "../api/types";
import { eventData } from "../api/types";
import { asNumber, fmtCount, fmtUsd, fmtUsdShort } from "./format";

export interface Meter {
  key: string;
  label: string;
  value: string;
  cap: string;
  ratio: number | null;
  detail: string;
}

type Spent = Record<string, unknown>;

/** Spend comes from the newest `budget.updated` event (any run), else the server run's ledger. */
export function budgetMeters(ledger: BudgetLedger, latest: FvEvent | null): { meters: Meter[]; runId: string | null } {
  const fromEvent = latest ? eventData(latest, "budget.updated")?.spent : null;
  const spent: Spent = fromEvent ?? ledger.spent;
  const caps = ledger.caps;
  const n = (v: unknown) => asNumber(v) ?? 0;
  const ratio = (value: number, cap: number | null) => (cap && cap > 0 ? value / cap : null);

  const usd = n(spent.usd);
  const usdCap = asNumber(caps.max_usd);
  const steps = n(spent.steps);
  const stepCap = asNumber(caps.max_steps);
  const tin = n(spent.input_tokens);
  const tout = n(spent.output_tokens);
  const inCap = asNumber(caps.max_input_tokens);
  const outCap = asNumber(caps.max_output_tokens);
  const intents = n(spent.intents);
  const intentCap = asNumber(caps.max_http_intents);
  const tokenRatio = Math.max(ratio(tin, inCap) ?? 0, ratio(tout, outCap) ?? 0);

  return {
    runId: latest?.run_id ?? null,
    meters: [
      { key: "usd", label: "Spend", value: fmtUsdShort(usd), cap: usdCap === null ? "" : fmtUsdShort(usdCap), ratio: ratio(usd, usdCap), detail: `${fmtUsd(usd)} of ${fmtUsd(usdCap)} (max_usd)` },
      { key: "steps", label: "Steps", value: fmtCount(steps), cap: fmtCount(stepCap), ratio: ratio(steps, stepCap), detail: `${steps} of ${stepCap ?? "—"} steps (max_steps)` },
      {
        key: "tokens",
        label: "Tokens",
        value: fmtCount(tin + tout),
        cap: "",
        ratio: inCap || outCap ? tokenRatio : null,
        detail: `input ${fmtCount(tin)} of ${fmtCount(inCap)} · output ${fmtCount(tout)} of ${fmtCount(outCap)}`,
      },
      { key: "intents", label: "Intents", value: fmtCount(intents), cap: fmtCount(intentCap), ratio: ratio(intents, intentCap), detail: `${intents} of ${intentCap ?? "—"} staged HTTP intents (max_http_intents)` },
    ],
  };
}
