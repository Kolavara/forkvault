import { Handle, Position, type Node, type NodeProps } from "@xyflow/react";
import { GitFork, Lock, ShieldBan } from "lucide-react";
import { memo } from "react";
import type { GraphNode } from "../../lib/graph";
import { TONE_COLOR, TONE_LABEL } from "../../lib/tones";
import { fmtCount, shortHash } from "../../lib/format";
import { laneColor } from "../../lib/lanes";
import { ActionIcon } from "../icons";

export interface CardData extends Record<string, unknown> {
  g: GraphNode;
  selected: boolean;
  role: "A" | "B" | null;
  recent: boolean;
  target: string | null;
}

export type CheckpointNodeT = Node<CardData, "checkpoint">;
export type AttemptNodeT = Node<CardData, "attempt">;

const hidden = { opacity: 0, width: 1, height: 1, minWidth: 0, minHeight: 0, border: 0, pointerEvents: "none" } as const;

/** Selection reticle: four corner ticks just outside the card (white, never vermilion). */
export function Reticle() {
  const tick = "absolute h-2 w-2 border-fg";
  return (
    <span aria-hidden="true" className="pointer-events-none absolute -inset-[5px]">
      <span className={`${tick} left-0 top-0 border-l border-t`} />
      <span className={`${tick} right-0 top-0 border-r border-t`} />
      <span className={`${tick} bottom-0 left-0 border-b border-l`} />
      <span className={`${tick} bottom-0 right-0 border-b border-r`} />
    </span>
  );
}

function RoleTag({ role }: { role: "A" | "B" | null }) {
  if (!role) return null;
  return <span className="absolute -right-2 -top-2 flex h-4 w-4 items-center justify-center rounded-xs bg-fg font-mono text-2xs font-semibold text-canvas">{role}</span>;
}

const SURFACE = {
  FS: { color: "var(--semantic-branch)", tint: "var(--branch-tint)" },
  DB: { color: "var(--surface-db)", tint: "var(--db-tint)" },
  HTTP: { color: "var(--semantic-staged)", tint: "var(--staged-tint)" },
} as const;

function Delta({ label, n }: { label: keyof typeof SURFACE; n: number }) {
  if (n <= 0) return null;
  const c = SURFACE[label];
  return (
    <span className="badge h-4 gap-1 border-transparent px-1.5" style={{ background: c.tint }}>
      <span className="h-1 w-1 rounded-full" style={{ background: c.color, boxShadow: `0 0 6px ${c.color}` }} aria-hidden="true" />
      <span style={{ color: c.color }}>{label}</span>
      <span className="text-fg">{n}</span>
    </span>
  );
}

function CheckpointCardImpl({ data }: NodeProps<CheckpointNodeT>) {
  const { g, selected, role, recent, target } = data;
  const s = g.summary;
  if (!s) return null;
  const color = TONE_COLOR[g.tone];
  const alerts = s.alerts.critical + s.alerts.warn;
  const isRoot = s.kind === "root";
  const tokens = s.usage.input_tokens + s.usage.output_tokens;
  return (
    <div
      className={`group relative h-full w-full rounded-md border transition-[border-color,box-shadow,transform] duration-200 ${recent ? "fv-arrive" : ""} ${selected ? "border-fg/60" : "border-line hover:-translate-y-px hover:border-line-strong"}`}
      style={{
        background: "var(--card-bg)",
        boxShadow: selected ? "var(--glow-select)" : `inset 0 1px 0 rgb(255 255 255 / 0.04), 0 10px 24px -14px rgb(0 0 0 / 0.9), 0 0 26px -16px ${color}`,
      }}
      aria-label={`Checkpoint ${shortHash(s.node_id)}, step ${s.seq}, ${TONE_LABEL[g.tone]}`}
    >
      <Handle type="target" position={Position.Top} style={hidden} isConnectable={false} />
      <Handle type="source" position={Position.Bottom} style={hidden} isConnectable={false} />
      <span className="absolute inset-y-1.5 left-0 w-[3px] rounded-r-full" style={{ background: color, boxShadow: `0 0 10px ${color}` }} aria-hidden="true" />
      {g.laneStart && g.heads.length === 0 && (
        <div className="absolute -top-[19px] left-0 flex h-4 items-center gap-1 font-mono text-2xs leading-none" style={{ color: laneColor(g.lane) }}>
          <GitFork size={10} strokeWidth={1.5} aria-hidden="true" />
          {g.lane}
        </div>
      )}
      {g.heads.length > 0 && (
        <div className="absolute -top-[19px] left-0 flex gap-1">
          {g.heads.map((h) => (
            <span
              key={h}
              className="flex h-4 items-center rounded-xs border px-1 font-mono text-2xs leading-none"
              style={{
                borderColor: laneColor(h),
                color: h === target ? "var(--bg-canvas)" : laneColor(h),
                background: h === target ? laneColor(h) : "var(--bg-canvas)",
              }}
            >
              {h}
            </span>
          ))}
        </div>
      )}
      {isRoot ? (
        <div className="flex h-full items-center gap-2 pl-3 pr-2.5">
          <span className="font-mono text-xs text-fg">{shortHash(s.node_id)}</span>
          <span className="text-2xs text-fg-3">root</span>
          {g.committed && <Lock size={11} strokeWidth={1.5} className="ml-auto text-commit" aria-label="committed" />}
        </div>
      ) : (
        <div className="flex h-full flex-col justify-between py-1.5 pl-3 pr-2.5">
          <div className="flex items-center gap-2 leading-4">
            <span className="font-mono text-xs text-fg">{shortHash(s.node_id)}</span>
            <span className="tnum font-mono text-2xs text-fg-3">#{s.seq}</span>
            <span className="ml-auto flex items-center gap-1.5">
              {s.outcome === "tool_error" && <span className="font-mono text-2xs text-staged">tool_error</span>}
              {g.committed && <Lock size={11} strokeWidth={1.5} className="text-commit" aria-label="committed" />}
            </span>
          </div>
          <div className="flex min-w-0 items-center gap-1.5 text-xs text-fg-2">
            <ActionIcon kind={s.action_kind} size={12} strokeWidth={1.5} className="shrink-0 text-fg-3" aria-hidden="true" />
            <span className="truncate font-mono text-2xs" title={`${s.action_kind ?? ""} ${s.action_target ?? ""}`}>
              {s.action_target ?? s.action_kind ?? "—"}
            </span>
          </div>
          <div className="flex h-4 items-center gap-1">
            <Delta label="FS" n={s.fs_changes} />
            <Delta label="DB" n={s.db_changes} />
            <Delta label="HTTP" n={s.intents_added} />
            {tokens > 0 && (
              <span className="badge h-4 border-transparent bg-elevated px-1.5 text-fg-2" title="model tokens this step">
                {fmtCount(tokens)} tok
              </span>
            )}
            {alerts > 0 && (
              <span className="ml-auto flex items-center gap-0.5 font-mono text-2xs" style={{ color: s.alerts.critical ? "var(--accent-signal)" : "var(--semantic-staged)" }} title={`${s.alerts.critical} critical, ${s.alerts.warn} warn`}>
                {s.alerts.critical > 0 && <ShieldBan size={11} strokeWidth={1.5} aria-hidden="true" />}
                {alerts}
              </span>
            )}
          </div>
        </div>
      )}
      {selected && <Reticle />}
      <RoleTag role={role} />
    </div>
  );
}

function AttemptCardImpl({ data }: NodeProps<AttemptNodeT>) {
  const { g, selected } = data;
  const a = g.attempt;
  if (!a) return null;
  return (
    <div
      className="hazard relative flex h-full w-full flex-col justify-center gap-0.5 overflow-visible rounded-md border px-2.5"
      style={{ borderColor: "color-mix(in srgb, var(--accent-signal) 70%, transparent)", boxShadow: "var(--glow-signal)" }}
      aria-label={`Blocked attempt ${a.code} on ${a.branch}`}
    >
      <Handle type="target" position={Position.Top} style={hidden} isConnectable={false} />
      <div className="flex items-center gap-1.5 leading-4">
        <ShieldBan size={12} strokeWidth={1.5} className="shrink-0 text-signal" aria-hidden="true" />
        <span className="whitespace-nowrap text-xs font-medium text-signal">{a.secret ? "Shield blocked" : a.kind === "aborted" ? "Aborted" : "Denied"}</span>
        <span className="ml-auto shrink-0 whitespace-nowrap font-mono text-2xs text-fg-2">{a.code}</span>
      </div>
      <span className="truncate font-mono text-2xs text-fg-2" title={a.reason}>
        {a.action ? `${a.action.kind} ${a.action.target}` : a.reason}
      </span>
      {selected && <Reticle />}
    </div>
  );
}

export const CheckpointCard = memo(CheckpointCardImpl);
export const AttemptCard = memo(AttemptCardImpl);
