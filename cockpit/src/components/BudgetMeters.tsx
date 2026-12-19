import { budgetMeters } from "../lib/budget";
import { useStepIndex } from "../state/derived";
import { useCockpit } from "../state/store";

function meterColor(ratio: number | null): string {
  if (ratio === null) return "var(--line-tick)";
  if (ratio >= 1) return "var(--accent-signal)";
  if (ratio >= 0.8) return "var(--semantic-staged)";
  return "var(--text-secondary)";
}

export function BudgetMeters() {
  const ledger = useCockpit((s) => s.status?.budget);
  const { latestBudget } = useStepIndex();
  if (!ledger) return null;
  const { meters, runId } = budgetMeters(ledger, latestBudget);
  return (
    <div className="flex items-center gap-4" role="group" aria-label={`Budget${runId ? ` for ${runId}` : ""}`}>
      {meters.map((m) => (
        <div key={m.key} className="w-[108px]" title={`${m.detail}${runId ? `\nrun ${runId}` : ""}`}>
          <div className="flex items-baseline justify-between gap-2 leading-4">
            <span className="text-2xs text-fg-3">{m.label}</span>
            <span className="tnum truncate font-mono text-2xs text-fg">
              {m.value}
              {m.cap && <span className="text-fg-3">/{m.cap}</span>}
            </span>
          </div>
          <div
            className="mt-1 h-[3px] w-full bg-line"
            role="meter"
            aria-label={m.label}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={m.ratio === null ? undefined : Math.round(Math.min(m.ratio, 1) * 100)}
            aria-valuetext={m.detail}
          >
            <div className="h-full transition-[width] duration-500" style={{ width: `${Math.min(m.ratio ?? 0, 1) * 100}%`, background: meterColor(m.ratio) }} />
          </div>
        </div>
      ))}
    </div>
  );
}
