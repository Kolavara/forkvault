import { describe, expect, it } from "vitest";
import { dag, events, head } from "../test/fixtures";
import { attemptId, buildGraph, committedSet, lineage } from "./graph";
import { indexSteps } from "./steps";

const { attempts } = indexSteps(events);

describe("buildGraph", () => {
  it("lays out every checkpoint plus the blocked attempt stub", () => {
    const g = buildGraph(dag, attempts, "TB");
    expect(g.nodes.filter((n) => n.kind === "checkpoint")).toHaveLength(dag.nodes.length);
    const stubs = g.nodes.filter((n) => n.kind === "attempt");
    expect(stubs).toHaveLength(1);
    expect(stubs[0]?.id).toBe(attemptId(attempts[0]!));
    expect(stubs[0]?.tone).toBe("blocked");
    expect(g.edges.filter((e) => e.kind === "attempt")).toHaveLength(1);
  });

  it("flows top-to-bottom in TB and left-to-right in LR", () => {
    for (const [dir, axis] of [["TB", "y"], ["LR", "x"]] as const) {
      const g = buildGraph(dag, attempts, dir);
      for (const e of g.edges) expect(g.byId.get(e.target)![axis]).toBeGreaterThan(g.byId.get(e.source)![axis]);
      expect(g.width).toBeGreaterThan(0);
      expect(g.height).toBeGreaterThan(0);
    }
  });

  it("marks heads and the first checkpoint of each forked lane", () => {
    const g = buildGraph(dag, attempts);
    for (const b of dag.branches) expect(g.byId.get(b.head)?.heads).toContain(b.name);
    const starts = g.nodes.filter((n) => n.laneStart).map((n) => n.lane).sort();
    expect(starts).toEqual(["aggressive", "careful"]);
  });

  it("gives alerting checkpoints the blocked tone and staged HTTP the staged tone", () => {
    const g = buildGraph(dag, attempts);
    for (const n of g.nodes) {
      const s = n.summary;
      if (!s || s.kind === "root") continue;
      if (s.alerts.critical > 0 || s.alerts.secrets > 0) expect(n.tone).toBe("blocked");
      else if (s.intents_added > 0) expect(n.tone).toBe("staged");
    }
  });
});

describe("committedSet and lineage", () => {
  it("treats the baseline and its ancestors as committed", () => {
    const c = committedSet(dag);
    expect(c.has(dag.baseline)).toBe(true);
    expect(c.size).toBe(lineage(dag, dag.baseline).size);
  });

  it("walks a head back to the root", () => {
    const ids = lineage(dag, head("careful"));
    const root = dag.nodes.find((n) => n.kind === "root")!;
    expect(ids.has(root.node_id)).toBe(true);
    expect(ids.has(head("aggressive"))).toBe(false);
    expect(lineage(dag, null).size).toBe(0);
  });
});
