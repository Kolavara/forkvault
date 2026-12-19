import { Box, GitCompareArrows, Maximize, Network, X } from "lucide-react";
import { motion } from "motion/react";
import { Suspense, lazy } from "react";
import { shortHash } from "../../lib/format";
import { useGraph } from "../../state/derived";
import { stage } from "../../state/stage";
import { armCompare, clearCompare, setView, useCockpit, type View } from "../../state/store";
import { ApprovalBar } from "../ApprovalBar";
import { PanelError, PanelLoading } from "../ErrorBoundary";
import { ErrorBoundary } from "../ErrorBoundary";
import { ICON } from "../../lib/icon";
import { DagCanvas } from "./DagCanvas";
import { SafetyHud } from "./SafetyHud";
import { TimeScrubber } from "./TimeScrubber";

const Vault3D = lazy(() => import("../vault3d/Vault3D"));

const VIEWS: { id: View; label: string; Icon: typeof Network; key: string }[] = [
  { id: "2d", label: "2D graph", Icon: Network, key: "1" },
  { id: "3d", label: "3D vault", Icon: Box, key: "2" },
];

function ViewSwitch() {
  const view = useCockpit((s) => s.view);
  return (
    <div role="tablist" aria-label="Stage view" className="flex h-7 rounded-sm border border-line bg-panel p-[2px]">
      {VIEWS.map(({ id, label, Icon, key }) => (
        <button
          key={id}
          role="tab"
          type="button"
          aria-selected={view === id}
          className={`relative flex items-center gap-1.5 rounded-xs px-2.5 text-xs font-medium ${view === id ? "text-fg" : "text-fg-2 hover:text-fg"}`}
          onClick={() => setView(id)}
          title={`${label} (${key})`}
        >
          {view === id && <motion.span layoutId="view-pill" className="absolute inset-0 rounded-xs border border-line-strong bg-elevated" transition={{ type: "spring", stiffness: 600, damping: 42 }} />}
          <Icon {...ICON} size={13} className="relative" />
          <span className="relative">{label}</span>
        </button>
      ))}
    </div>
  );
}

function CompareControl() {
  const compare = useCockpit((s) => s.compare);
  const active = compare.armed || compare.a !== null;
  let text = "Compare";
  if (compare.armed && !compare.a) text = "Pick A";
  else if (compare.a && !compare.b) text = `${shortHash(compare.a)} → pick B`;
  else if (compare.a && compare.b) text = `${shortHash(compare.a)} → ${shortHash(compare.b)}`;
  return (
    <div className="flex">
      <button
        type="button"
        className={`ctl ${active ? "rounded-r-none border-fg/50 text-fg" : ""}`}
        onClick={armCompare}
        aria-pressed={active}
        title="Compare two checkpoints (C, or Shift+click two nodes)"
      >
        <GitCompareArrows {...ICON} />
        <span className={active ? "font-mono text-xs" : ""}>{text}</span>
      </button>
      {active && (
        <button type="button" className="ctl ctl-icon -ml-px rounded-l-none border-fg/50" onClick={clearCompare} aria-label="Clear compare">
          <X {...ICON} size={12} />
        </button>
      )}
    </div>
  );
}

const LEGEND = [
  { label: "committed", color: "var(--semantic-commit)" },
  { label: "uncommitted", color: "var(--semantic-branch)" },
  { label: "staged HTTP", color: "var(--semantic-staged)" },
  { label: "blocked", color: "var(--accent-signal)" },
];

export function Stage() {
  const view = useCockpit((s) => s.view);
  const graph = useGraph(view === "3d" ? "LR" : "TB");
  const loadError = useCockpit((s) => s.loadError);
  return (
    <section className="relative flex h-full min-w-0 flex-col" aria-label="DAG stage">
      {/* Toolbar and approvals live in the flow: the canvas shrinks rather than hiding checkpoints. */}
      <div className="relative z-10 flex shrink-0 items-center gap-2 border-b border-line bg-panel/70 px-3 py-2 backdrop-blur-md">
        <ViewSwitch />
        <CompareControl />
        <button type="button" className="ctl ctl-icon" onClick={() => stage().fit()} aria-label="Fit view" title="Fit view (F)">
          <Maximize {...ICON} size={13} />
        </button>
        <ul className="ml-auto hidden items-center gap-3 px-1 min-[1360px]:flex" aria-label="Legend">
          {LEGEND.map((l) => (
            <li key={l.label} className="flex items-center gap-1.5 text-2xs text-fg-2">
              <span className="h-1.5 w-1.5 rounded-full" style={{ background: l.color, boxShadow: `0 0 6px ${l.color}` }} aria-hidden="true" />
              {l.label}
            </li>
          ))}
        </ul>
      </div>
      <ApprovalBar />
      <div className="relative min-h-0 flex-1">
        {graph && <SafetyHud />}
        {loadError && !graph ? (
          <div className="flex h-full items-center justify-center">
            <PanelError error={loadError} />
          </div>
        ) : !graph ? (
          <PanelLoading label="Loading DAG" />
        ) : view === "2d" ? (
          <DagCanvas graph={graph} />
        ) : (
          <ErrorBoundary resetKey={view}>
            <Suspense fallback={<PanelLoading label="Loading 3D engine" />}>
              <Vault3D graph={graph} />
            </Suspense>
          </ErrorBoundary>
        )}
      </div>
      {graph && <TimeScrubber graph={graph} />}
    </section>
  );
}
