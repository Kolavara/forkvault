import { Box, Network, RotateCcw } from "lucide-react";
import { useReducedMotion } from "motion/react";
import { useEffect, useMemo, useRef, useState } from "react";
import type { GraphModel } from "../../lib/graph";
import { shortHash } from "../../lib/format";
import { registerStage } from "../../state/stage";
import { activateNode, select, setView, useCockpit } from "../../state/store";
import { ICON } from "../../lib/icon";
import { VaultScene, type Marks } from "./scene";
import { hasWebGL } from "./webgl";

const CANVAS_LABEL = "3D vault: checkpoints as blocks on branch rails. Use the 2D graph for keyboard navigation.";

interface Hover {
  id: string;
  x: number; // relative to the stage
  y: number;
  width: number;
}

function Tooltip({ graph, hover }: { graph: GraphModel; hover: Hover }) {
  const g = graph.byId.get(hover.id);
  if (!g) return null;
  const s = g.summary;
  const a = g.attempt;
  return (
    <div
      className="pointer-events-none absolute z-20 w-[240px] rounded-sm border border-line-strong bg-elevated px-2.5 py-2"
      style={{ left: Math.min(hover.x + 14, hover.width - 250), top: hover.y + 14, boxShadow: "var(--shadow-float)" }}
    >
      {s && (
        <>
          <div className="flex items-baseline justify-between font-mono text-xs">
            <span>{shortHash(s.node_id, 12)}</span>
            <span className="tnum text-fg-3">#{s.seq}</span>
          </div>
          <div className="mt-0.5 truncate font-mono text-2xs text-fg-2">{s.action_kind ? `${s.action_kind} ${s.action_target ?? ""}` : "root"}</div>
          <div className="tnum mt-1 font-mono text-2xs text-fg-3">
            fs {s.fs_changes} · db {s.db_changes} · http {s.intents_added}
            {g.committed && <span className="text-commit"> · committed</span>}
          </div>
        </>
      )}
      {a && (
        <>
          <div className="text-xs font-medium text-signal">Blocked · {a.code}</div>
          <div className="mt-0.5 line-clamp-2 text-2xs text-fg-2">{a.reason}</div>
        </>
      )}
    </div>
  );
}

function Fallback() {
  return (
    <div className="flex h-full items-center justify-center">
      <div className="w-[340px] rounded-sm border border-line bg-panel p-4" role="status">
        <div className="flex items-center gap-2 text-sm font-medium">
          <Box {...ICON} className="text-fg-3" />
          3D vault needs WebGL
        </div>
        <p className="mt-1.5 text-xs text-fg-2">This browser could not create a WebGL context. The 2D graph shows the same DAG.</p>
        <button type="button" className="ctl mt-3" onClick={() => setView("2d")}>
          <Network {...ICON} />
          Open 2D graph
        </button>
      </div>
    </div>
  );
}

export default function Vault3D({ graph }: { graph: GraphModel }) {
  const [supported] = useState(hasWebGL);
  if (!supported) return <Fallback />;
  return <Vault3DCanvas graph={graph} />;
}

function Vault3DCanvas({ graph }: { graph: GraphModel }) {
  const host = useRef<HTMLDivElement>(null);
  const sceneRef = useRef<VaultScene | null>(null);
  const graphRef = useRef(graph);
  const marksRef = useRef<Marks>({ selected: null, a: null, b: null, recent: new Set() });
  const reduce = useReducedMotion() ?? false;
  const [hover, setHover] = useState<Hover | null>(null);
  const selection = useCockpit((s) => s.selection);
  const compare = useCockpit((s) => s.compare);
  const recent = useCockpit((s) => s.recent);
  const marks = useMemo<Marks>(
    () => ({ selected: selection?.id ?? null, a: compare.a, b: compare.b, recent: new Set(Object.keys(recent)) }),
    [selection, compare.a, compare.b, recent],
  );

  useEffect(() => {
    graphRef.current = graph;
    marksRef.current = marks;
  });

  // Build the scene once per mount (and when reduced-motion flips); tear everything down after.
  // Each scene owns a fresh <canvas>: dispose() forces context loss, and a canvas whose context was
  // lost cannot host the next renderer (StrictMode remounts would otherwise render black).
  useEffect(() => {
    const box = host.current;
    if (!box) return;
    const el = document.createElement("canvas");
    el.className = "block h-full w-full cursor-grab";
    el.setAttribute("aria-label", CANVAS_LABEL);
    box.prepend(el);
    const scene = new VaultScene(
      el,
      {
        onHover: (id, x, y) => {
          const r = box.getBoundingClientRect();
          setHover(id ? { id, x: x - r.left, y: y - r.top, width: r.width } : null);
        },
        onPick: (id, shift) => {
          if (!id) return select(null);
          if (id.startsWith("attempt:")) select({ kind: "attempt", id });
          else activateNode(id, shift);
        },
      },
      reduce,
    );
    sceneRef.current = scene;
    const rect = box.getBoundingClientRect();
    scene.resize(rect.width, rect.height);
    scene.setGraph(graphRef.current, true);
    scene.setMarks(marksRef.current);
    const ro = new ResizeObserver(([entry]) => entry && scene.resize(entry.contentRect.width, entry.contentRect.height));
    ro.observe(box);
    const unregister = registerStage({ fit: () => scene.resetCamera(), focus: (id) => scene.focus(id) });
    return () => {
      unregister();
      ro.disconnect();
      scene.dispose();
      el.remove();
      sceneRef.current = null;
    };
  }, [reduce]);

  useEffect(() => {
    sceneRef.current?.setGraph(graph, false);
  }, [graph]);

  useEffect(() => {
    sceneRef.current?.setMarks(marks);
  }, [marks]);

  return (
    <div ref={host} className="relative h-full w-full overflow-hidden">
      {hover && <Tooltip graph={graph} hover={hover} />}
      <div className="absolute bottom-3 left-3 flex items-center gap-3">
        <button type="button" className="ctl" onClick={() => sceneRef.current?.resetCamera()}>
          <RotateCcw {...ICON} />
          Reset camera
        </button>
        <span className="text-2xs text-fg-3">Drag to orbit · right-drag to pan · scroll to zoom · Shift+click to compare</span>
      </div>
    </div>
  );
}
