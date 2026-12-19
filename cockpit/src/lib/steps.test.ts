import { describe, expect, it } from "vitest";
import type { FvEvent } from "../api/types";
import { dag, events, head } from "../test/fixtures";
import { attemptParent, indexSteps } from "./steps";

describe("indexSteps", () => {
  const index = indexSteps(events);

  it("maps every checkpoint.created to its step trace", () => {
    const created = events.filter((e) => e.type === "checkpoint.created");
    expect(index.byNode.size).toBe(created.length);
    for (const e of created) expect(index.byNode.get(e.node_id ?? "")?.end).toBe("checkpoint");
  });

  it("turns a denied step into an attempt, never a node (denied steps create no Node)", () => {
    expect(index.attempts).toHaveLength(1);
    const [a] = index.attempts;
    expect(a).toMatchObject({ branch: "aggressive", stepSeq: 10, kind: "denied", code: "FV-SEC-002", secret: true, critical: true });
    expect(a?.action?.kind).toBe("proc.exec");
    expect(a?.trace.nodeId).toBeNull();
  });

  it("tracks the newest budget event", () => {
    expect(index.latestBudget).toBe(events.filter((e) => e.type === "budget.updated").at(-1));
  });

  it("separates repeated step_seq values into distinct step instances", () => {
    const base: Omit<FvEvent, "event_id" | "seq" | "type" | "data"> = {
      schema: "forkvault.event/v1", ts: "2026-01-01T00:00:00Z", run_id: "r", branch: "b", step_seq: 3, node_id: null, severity: "info",
    } as never;
    const mk = (seq: number, type: string, data: object = {}): FvEvent => ({ ...base, event_id: `e${seq}`, seq, type, data }) as never;
    const idx = indexSteps([
      mk(1, "step.started"),
      mk(2, "step.denied", { code: "FV-POL-001", reason: "nope", rule_id: "r1" }),
      mk(3, "step.started"),
      mk(4, "step.aborted", { code: "FV-ABORT", reason: "user" }),
    ]);
    expect(idx.attempts.map((a) => [a.kind, a.key])).toEqual([
      ["denied", "r|b|3|1"],
      ["aborted", "r|b|3|2"],
    ]);
  });

  it("flags a branch whose last commit event was partial, and records flushed intents", () => {
    const mk = (seq: number, type: string, data: object): FvEvent =>
      ({ schema: "forkvault.event/v1", event_id: `c${seq}`, seq, ts: "t", run_id: "r", branch: "main", step_seq: null, node_id: null, type, severity: "info", data }) as never;
    const idx = indexSteps([
      mk(1, "commit.started", {}),
      mk(2, "commit.intent_flushed", { intent_id: "i1", ok: true }),
      mk(3, "commit.intent_flushed", { intent_id: "i2", ok: false }),
      mk(4, "commit.partial", {}),
    ]);
    expect(idx.partialBranches).toEqual(new Set(["main"]));
    expect(idx.intentState.get("i1")).toBe("flushed");
    expect(idx.intentState.get("i2")).toBe("failed");
  });
});

describe("attemptParent", () => {
  it("anchors the denied attempt on the aggressive checkpoint it was made from (seq - 1)", () => {
    const [a] = indexSteps(events).attempts;
    if (!a) throw new Error("fixture has an attempt");
    const parent = attemptParent(a, dag.nodes, head("aggressive"));
    const node = dag.nodes.find((n) => n.node_id === parent);
    expect(node).toMatchObject({ seq: 9, branch_at_creation: "aggressive" });
  });

  it("falls back to walking back from the branch head", () => {
    const [a] = indexSteps(events).attempts;
    if (!a) throw new Error("fixture has an attempt");
    const stranger = { ...a, branch: "elsewhere" };
    const parent = attemptParent(stranger, dag.nodes, head("aggressive"));
    expect(dag.nodes.find((n) => n.node_id === parent)?.seq).toBe(9);
    expect(attemptParent(stranger, dag.nodes, undefined)).toBeNull();
  });
});
