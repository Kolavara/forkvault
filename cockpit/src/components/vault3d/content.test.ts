import { describe, expect, it, vi } from "vitest";
import { buildGraph } from "../../lib/graph";
import { indexSteps } from "../../lib/steps";
import { dag, events } from "../../test/fixtures";
import { buildContent, collectResources, disposeContent, laneLevels } from "./content";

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
});
