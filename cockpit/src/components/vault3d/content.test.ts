import { describe, expect, it, vi } from "vitest";
import { buildGraph } from "../../lib/graph";
import { indexSteps } from "../../lib/steps";
import { dag, events } from "../../test/fixtures";
import { BLOCK, ROOT_SCALE, buildContent, collectResources, disposeContent, laneLevels } from "./content";

const graph = buildGraph(dag, indexSteps(events).attempts, "LR");

describe("3D vault content", () => {
  it("places every node and makes checkpoints and attempts pickable", () => {
    const content = buildContent(graph);
    expect(content.positions.size).toBe(graph.nodes.length);
    expect(content.pickables).toHaveLength(graph.nodes.length);
    expect(content.curves.size).toBe(graph.edges.length);
    expect(laneLevels(graph).get("main")).toBe(0);
    expect(content.bounds.max.x).toBeGreaterThan(content.bounds.min.x);
    disposeContent(content);
  });

  it("tracks every GPU resource it allocates and frees all of them (no leaks on rebuild)", () => {
    const content = buildContent(graph);
    const reachable = collectResources(content.group);
    expect(reachable.size).toBeGreaterThan(0);
    for (const r of reachable) expect(content.disposables.has(r)).toBe(true);
    const spies = [...reachable].map((r) => vi.spyOn(r, "dispose"));
    disposeContent(content);
    for (const s of spies) expect(s).toHaveBeenCalledTimes(1);
    expect(content.group.parent).toBeNull();
    expect(content.disposables.size).toBe(0);
  });

  it("starts every edge exactly on the source block's face (the narrower root leaves no gap)", () => {
    const content = buildContent(graph);
    for (const e of graph.edges) {
      const a = content.positions.get(e.source)!;
      const b = content.positions.get(e.target)!;
      const curve = content.curves.get(e.id)!.curve;
      const half = (id: string) => (graph.byId.get(id)?.summary?.kind === "root" ? BLOCK.w * ROOT_SCALE : BLOCK.w) / 2;
      expect(curve.v0.x).toBeCloseTo(a.x + half(e.source), 6);
      expect(curve.v3.x).toBeCloseTo(b.x - half(e.target), 6);
    }
    expect(graph.edges.some((e) => graph.byId.get(e.source)?.summary?.kind === "root")).toBe(true);
    disposeContent(content);
  });
});
