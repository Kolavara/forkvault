import { describe, expect, it } from "vitest";
import { dag, events, head } from "../test/fixtures";
import { buildGraph, lineage } from "./graph";
import { indexSteps } from "./steps";
import { branchTimeline, nextTick, tickIndex } from "./timeline";

const graph = buildGraph(dag, indexSteps(events).attempts);

describe("branchTimeline", () => {
  it("walks a branch from the root to its head, oldest first", () => {
    for (const b of dag.branches) {
      const ticks = branchTimeline(graph, b.head);
      expect(ticks.at(-1)?.id).toBe(b.head);
      expect(ticks[0]?.node.summary?.kind).toBe("root");
      expect(new Set(ticks.map((t) => t.id))).toEqual(lineage(dag, b.head));
      for (let i = 1; i < ticks.length; i++) expect(ticks[i]!.seq).toBeGreaterThan(ticks[i - 1]!.seq);
    }
  });

  it("never includes blocked attempts (they are not checkpoints)", () => {
    const ticks = branchTimeline(graph, head("aggressive"));
    expect(ticks.every((t) => t.node.kind === "checkpoint")).toBe(true);
  });

  it("is empty for an unknown or missing head", () => {
    expect(branchTimeline(graph, undefined)).toEqual([]);
    expect(branchTimeline(graph, "sha256:nope")).toEqual([]);
  });
});

describe("tickIndex / nextTick", () => {
  const ticks = branchTimeline(graph, head("careful"));

  it("locates the selection on the timeline", () => {
    expect(tickIndex(ticks, ticks[2]!.id)).toBe(2);
    expect(tickIndex(ticks, null)).toBe(-1);
    expect(tickIndex(ticks, "sha256:elsewhere")).toBe(-1);
  });

  it("plays forward from the root and stops at the head", () => {
    expect(nextTick(ticks, -1)?.id).toBe(ticks[0]!.id);
    expect(nextTick(ticks, 0)?.id).toBe(ticks[1]!.id);
    expect(nextTick(ticks, ticks.length - 1)).toBeNull();
  });
});
