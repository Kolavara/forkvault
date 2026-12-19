import { describe, expect, it } from "vitest";
import { events, status } from "../test/fixtures";
import { budgetMeters } from "./budget";

describe("budgetMeters", () => {
  const ledger = status.budget;
  const latest = events.filter((e) => e.type === "budget.updated").at(-1) ?? null;

  it("prefers the newest budget.updated event over the server ledger", () => {
    const { meters, runId } = budgetMeters(ledger, latest);
    expect(runId).toBe(latest?.run_id);
    const steps = meters.find((m) => m.key === "steps");
    expect(steps?.value).toBe(String((latest?.data as { spent: { steps: number } }).spent.steps));
    for (const m of meters) if (m.ratio !== null) expect(m.ratio).toBeGreaterThanOrEqual(0);
  });

  it("reports no ratio when a cap is absent", () => {
    const { meters } = budgetMeters({ ...ledger, caps: {} }, null);
    expect(meters.every((m) => m.ratio === null)).toBe(true);
  });
});
