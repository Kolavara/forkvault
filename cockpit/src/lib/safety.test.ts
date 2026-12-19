import { describe, expect, it } from "vitest";
import type { FvEvent } from "../api/types";
import { dag, events } from "../test/fixtures";
import { committedSet } from "./graph";
import { safetySummary } from "./safety";
import { indexSteps } from "./steps";

const index = indexSteps(events);

function synthetic(type: string, seq: number): FvEvent {
  return { ...events[0]!, type, seq, event_id: `synthetic-${seq}`, data: {} };
}

describe("safetySummary", () => {
  it("counts what the vault held back in the real demo run", () => {
    const s = safetySummary(dag, events, index, 0);
    expect(s.blocked).toBe(index.attempts.length);
    expect(s.blocked).toBeGreaterThan(0);
    expect(s.secrets).toBe(events.filter((e) => e.type === "secret.detected").length);
    expect(s.checkpoints).toBe(dag.nodes.filter((n) => n.kind !== "root").length);
    const committed = committedSet(dag);
    const held = dag.nodes.filter((n) => !committed.has(n.node_id)).reduce((t, n) => t + n.intents_added, 0);
    expect(s.heldIntents).toBe(held);
    expect(s.heldIntents).toBeGreaterThan(0);
  });

  it("is sealed until a commit lands, and committed afterwards", () => {
    expect(safetySummary(dag, events, index, 0).posture).toBe("sealed");
    const after = [...events, synthetic("commit.completed", 99_001)];
    const s = safetySummary(dag, after, index, 0);
    expect(s.posture).toBe("committed");
    expect(s.commits).toBe(1);
  });

  it("asks for a human while an approval is pending or a commit is partial", () => {
    expect(safetySummary(dag, events, index, 1).posture).toBe("attention");
    const partial = { ...index, partialBranches: new Set(["main"]) };
    expect(safetySummary(dag, events, partial, 0).posture).toBe("attention");
  });

  it("puts an integrity violation above everything else", () => {
    const after = [...events, synthetic("integrity.violation", 99_002)];
    const s = safetySummary(dag, after, index, 3);
    expect(s.posture).toBe("breach");
    expect(s.integrity).toBe(1);
  });

  it("handles an empty vault before the DAG loads", () => {
    const s = safetySummary(null, [], { attempts: [], intentState: new Map(), partialBranches: new Set() }, 0);
    expect(s).toMatchObject({ posture: "sealed", blocked: 0, secrets: 0, heldIntents: 0, checkpoints: 0 });
  });
});
