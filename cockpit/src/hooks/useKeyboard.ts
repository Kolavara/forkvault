import { useEffect } from "react";
import { graphFor, stepIndexFor } from "../state/derived";
import { stage } from "../state/stage";
import { armCompare, escape, select, setPalette, setView, toggleConsole, useCockpit } from "../state/store";

function typing(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  return !!el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.isContentEditable);
}

/** J: next checkpoint along the lane (child), K: previous (parent). */
export function step(direction: 1 | -1): void {
  const s = useCockpit.getState();
  if (!s.dag) return;
  const graph = graphFor(s.dag, stepIndexFor(s.events).attempts);
  const current = s.selection?.kind === "node" ? graph.byId.get(s.selection.id) : undefined;
  let next: string | undefined;
  if (!current) next = s.status?.branches.find((b) => b.name === s.targetBranch)?.head ?? s.dag.baseline;
  else if (direction === -1) next = current.summary?.parent ?? undefined;
  else {
    const children = graph.edges.filter((e) => e.source === current.id && e.kind === "lineage").map((e) => graph.byId.get(e.target)!);
    next = (children.find((c) => c.lane === current.lane) ?? children[0])?.id;
  }
  if (!next) return;
  select({ kind: "node", id: next });
  stage().focus(next);
}

export function useKeyboard(): void {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        return setPalette(!useCockpit.getState().paletteOpen);
      }
      if (e.key === "Escape") return escape();
      const s = useCockpit.getState();
      if (e.ctrlKey || e.metaKey || e.altKey || typing(e.target) || s.paletteOpen || s.dialog) return;
      const actions: Record<string, () => void> = {
        "`": toggleConsole,
        "1": () => setView("2d"),
        "2": () => setView("3d"),
        j: () => step(1),
        k: () => step(-1),
        c: armCompare,
        f: () => stage().fit(),
      };
      const action = actions[e.key.toLowerCase()];
      if (!action) return;
      e.preventDefault();
      action();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
}
