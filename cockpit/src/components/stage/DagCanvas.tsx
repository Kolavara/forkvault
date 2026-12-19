import { Background, BackgroundVariant, Controls, MiniMap, ReactFlow, ReactFlowProvider, useReactFlow, type Node, type NodeMouseHandler } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { useReducedMotion } from "motion/react";
import { useEffect, useMemo, useRef } from "react";
import type { GraphModel, GraphNode } from "../../lib/graph";
import { registerStage } from "../../state/stage";
import { activateNode, select, useCockpit } from "../../state/store";
import { TONE_COLOR } from "../../lib/tones";
import { AttemptCard, CheckpointCard, type AttemptNodeT, type CardData, type CheckpointNodeT } from "./CheckpointCard";
import { PulseEdge, type PulseEdgeT } from "./PulseEdge";

const READABLE_ZOOM = 0.7;
const nodeTypes = { checkpoint: CheckpointCard, attempt: AttemptCard };
const edgeTypes = { pulse: PulseEdge };

const EDGE_COLOR = {
  committed: "color-mix(in srgb, var(--semantic-commit) 70%, transparent)",
  main: "var(--border-strong)",
  branch: "color-mix(in srgb, var(--semantic-branch) 70%, transparent)",
  blocked: "var(--accent-signal)",
} as const;

function minimapColor(node: Node<CardData>): string {
  return TONE_COLOR[node.data.g.tone];
}

function Flow({ graph }: { graph: GraphModel }) {
  const selection = useCockpit((s) => s.selection);
  const compare = useCockpit((s) => s.compare);
  const recent = useCockpit((s) => s.recent);
  const target = useCockpit((s) => s.targetBranch);
  const reduce = useReducedMotion() ?? false;
  const flow = useReactFlow();
  const fitted = useRef(false);
  const frame = useRef<HTMLDivElement>(null);

  const nodes = useMemo<(CheckpointNodeT | AttemptNodeT)[]>(
    () =>
      graph.nodes.map((g) => ({
        id: g.id,
        type: g.kind,
        position: { x: g.x - g.w / 2, y: g.y - g.h / 2 },
        width: g.w,
        height: g.h,
        draggable: false,
        connectable: false,
        selectable: false,
        focusable: true,
        data: {
          g,
          selected: selection?.id === g.id,
          role: compare.a === g.id ? "A" : compare.b === g.id ? "B" : null,
          recent: g.id in recent,
          target,
        },
      })),
    [graph, selection, compare.a, compare.b, recent, target],
  );

  const edges = useMemo<PulseEdgeT[]>(
    () =>
      graph.edges.map((e) => ({
        id: e.id,
        source: e.source,
        target: e.target,
        type: "pulse",
        selectable: false,
        focusable: false,
        data: {
          color: EDGE_COLOR[e.tone],
          dashed: e.kind === "attempt",
          pulse: !reduce && e.target in recent,
          emphasis: e.target in recent,
          flowing: !reduce && e.tone !== "committed" && e.kind === "lineage",
        },
      })),
    [graph, recent, reduce],
  );

  useEffect(
    () =>
      registerStage({
        fit: () => void flow.fitView({ padding: 0.15, duration: reduce ? 0 : 280, maxZoom: 1.1 }),
        focus: (id) => {
          const g = graph.byId.get(id);
          // A zero-sized frame (hidden or collapsed stage) would produce a NaN viewport.
          if (g && frame.current?.clientWidth) void flow.setCenter(g.x, g.y, { zoom: Math.max(flow.getZoom(), 0.85), duration: reduce ? 0 : 260 });
        },
      }),
    [flow, graph, reduce],
  );

  // Frame once when the first graph arrives; afterwards the camera is the user's. A DAG that
  // would only fit at an unreadable zoom opens on the newest checkpoint instead (where the agents
  // are working, usually below the forks), falling back to the target head. F fits everything.
  useEffect(() => {
    const box = frame.current?.getBoundingClientRect();
    if (fitted.current || graph.nodes.length === 0 || !box || box.width === 0) return;
    fitted.current = true;
    const fitZoom = Math.min(box.width / (graph.width + 80), box.height / (graph.height + 80));
    const anchor = newestCheckpoint(graph) ?? graph.byId.get(useCockpit.getState().status?.branches.find((b) => b.name === target)?.head ?? "");
    requestAnimationFrame(() => {
      if (fitZoom >= READABLE_ZOOM || !anchor) return void flow.fitView({ padding: 0.15, maxZoom: 1.1 });
      // Columns fit across when possible; the anchor sits low, so the history leading to it shows.
      const zoom = Math.max(READABLE_ZOOM, Math.min(1, (box.width - 48) / graph.width));
      const x = graph.width * zoom <= box.width ? (box.width - graph.width * zoom) / 2 : box.width / 2 - anchor.x * zoom;
      void flow.setViewport({ x, y: box.height * 0.72 - anchor.y * zoom, zoom });
    });
  }, [flow, graph, target]);

  const onNodeClick: NodeMouseHandler = (event, node) => {
    if (node.type === "attempt") select({ kind: "attempt", id: node.id });
    else activateNode(node.id, event.shiftKey);
  };

  return (
    <div ref={frame} className="h-full w-full">
    <ReactFlow
      className="fv-flow"
      nodes={nodes}
      edges={edges}
      nodeTypes={nodeTypes}
      edgeTypes={edgeTypes}
      onNodeClick={onNodeClick}
      onPaneClick={() => select(null)}
      nodesDraggable={false}
      nodesConnectable={false}
      elementsSelectable={false}
      minZoom={0.15}
      maxZoom={2}
      proOptions={{ hideAttribution: true }}
      fitViewOptions={{ padding: 0.15 }}
      zoomOnDoubleClick={false}
    >
      <Background variant={BackgroundVariant.Dots} gap={16} size={1} color="var(--grid-dot)" bgColor="transparent" />
      <MiniMap pannable zoomable nodeColor={minimapColor} nodeStrokeWidth={0} nodeBorderRadius={2} maskColor="rgb(6 7 10 / 0.7)" ariaLabel="DAG overview" style={{ width: 168, height: 92 }} />
      <Controls showInteractive={false} position="bottom-left" />
    </ReactFlow>
    </div>
  );
}

function newestCheckpoint(graph: GraphModel): GraphNode | undefined {
  let best: GraphNode | undefined;
  for (const n of graph.nodes) {
    const at = n.summary?.created_at;
    if (at && (!best?.summary?.created_at || at > best.summary.created_at)) best = n;
  }
  return best;
}

export function DagCanvas({ graph }: { graph: GraphModel }) {
  return (
    <ReactFlowProvider>
      <Flow graph={graph} />
    </ReactFlowProvider>
  );
}
