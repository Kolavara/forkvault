import { ArrowUpLeft, Lock, ShieldBan } from "lucide-react";
import type { NodeSummary } from "../../api/types";
import { fmtClock, fmtUsd, shortHash } from "../../lib/format";
import { jumpTo } from "../../state/navigation";
import { useCockpit } from "../../state/store";
import { laneColor } from "../../lib/lanes";
import { CopyButton } from "../CopyButton";
import { ActionIcon } from "../icons";

export function Digest({ id }: { id: string }) {
  return (
    <div className="flex items-start gap-2">
      <code className="min-w-0 flex-1 select-all break-all font-mono text-2xs leading-[15px] text-fg-2">{id}</code>
      <CopyButton value={id} label="Copy full digest" />
    </div>
  );
}

export function NodeHeader({ s, committed }: { s: NodeSummary; committed: boolean }) {
  const compare = useCockpit((st) => st.compare);
  const role = compare.a === s.node_id ? "A" : compare.b === s.node_id ? "B" : null;
  const lane = s.branch_at_creation ?? "main";
  return (
    <header className="shrink-0 space-y-2 border-b border-line px-4 pb-3 pt-3.5">
      <div className="flex items-center gap-2">
        <ActionIcon kind={s.action_kind} size={15} strokeWidth={1.5} className="text-fg-3" aria-hidden="true" />
        <h2 className="text-[15px] font-semibold tracking-[-0.01em]">{s.kind === "root" ? "Root checkpoint" : `Step ${s.seq}`}</h2>
        {s.action_kind && <span className="font-mono text-xs text-fg-2">{s.action_kind}</span>}
        <span className="ml-auto flex items-center gap-1.5">
          {role && <span className="flex h-5 w-5 items-center justify-center rounded-xs bg-fg font-mono text-2xs font-semibold text-canvas">{role}</span>}
          {s.alerts.critical > 0 && (
            <span className="badge h-5 border-signal/60 text-signal">
              <ShieldBan size={11} strokeWidth={1.5} aria-hidden="true" />
              {s.alerts.critical} critical
            </span>
          )}
          {committed ? (
            <span className="badge h-5 border-commit/50 text-commit">
              <Lock size={11} strokeWidth={1.5} aria-hidden="true" />
              committed
            </span>
          ) : (
            s.outcome && (
              <span className="badge h-5" style={s.outcome === "tool_error" ? { color: "var(--semantic-staged)", borderColor: "color-mix(in srgb, var(--semantic-staged) 50%, transparent)" } : undefined}>
                {s.outcome}
              </span>
            )
          )}
        </span>
      </div>
      {s.action_target && (
        <div className="truncate font-mono text-sm text-fg" title={s.action_target}>
          {s.action_target}
        </div>
      )}
      <Digest id={s.node_id} />
      <div className="tnum flex flex-wrap items-center gap-x-3 gap-y-1 text-2xs text-fg-3">
        {s.parent ? (
          <button type="button" className="flex items-center gap-1 font-mono text-fg-2 hover:text-fg" onClick={() => jumpTo(s.parent!)} title="Go to parent checkpoint">
            <ArrowUpLeft size={11} strokeWidth={1.5} aria-hidden="true" />
            parent {shortHash(s.parent)}
          </button>
        ) : (
          <span>no parent</span>
        )}
        <span className="flex items-center gap-1.5">
          <span className="h-2 w-[3px]" style={{ background: laneColor(lane) }} aria-hidden="true" />
          <span className="font-mono text-fg-2">{lane}</span>
        </span>
        <span className="font-mono">{fmtClock(s.created_at)}</span>
        <span title="lineage spend, root to this checkpoint">
          <span className="font-mono text-fg-2">{fmtUsd(s.cumulative_usd)}</span> lineage
        </span>
        {(s.usage.input_tokens > 0 || s.usage.output_tokens > 0) && (
          <span className="font-mono">
            {s.usage.input_tokens} in · {s.usage.output_tokens} out
          </span>
        )}
      </div>
    </header>
  );
}
