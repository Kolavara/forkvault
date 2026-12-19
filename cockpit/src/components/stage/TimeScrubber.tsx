import { History, Pause, Play, SkipBack, SkipForward } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { shortHash } from "../../lib/format";
import type { GraphModel } from "../../lib/graph";
import { ICON } from "../../lib/icon";
import { laneColor } from "../../lib/lanes";
import { branchTimeline, nextTick, tickIndex, type Tick } from "../../lib/timeline";
import { TONE_COLOR, TONE_LABEL } from "../../lib/tones";
import { stage } from "../../state/stage";
import { select, useCockpit } from "../../state/store";

export const PLAY_MS = 900;

function goTo(tick: Tick): void {
  select({ kind: "node", id: tick.id });
  stage().focus(tick.id);
}

/**
 * Time travel along the target branch: every checkpoint from the root to the head, scrubbable
 * and playable. Selecting a tick opens that checkpoint in the Inspector and moves the camera.
 */
export function TimeScrubber({ graph }: { graph: GraphModel }) {
  const target = useCockpit((s) => s.targetBranch);
  const head = useCockpit((s) => s.status?.branches.find((b) => b.name === s.targetBranch)?.head);
  const selected = useCockpit((s) => (s.selection?.kind === "node" ? s.selection.id : null));
  const ticks = useMemo(() => branchTimeline(graph, head), [graph, head]);
  const at = tickIndex(ticks, selected);
  const [playing, setPlaying] = useState(false);

  useEffect(() => {
    if (!playing) return;
    const timer = setTimeout(() => {
      const next = nextTick(ticks, at === ticks.length - 1 ? -1 : at);
      if (next) goTo(next);
      if (!next || next.id === ticks.at(-1)?.id) setPlaying(false);
    }, at === -1 ? 0 : PLAY_MS);
    return () => clearTimeout(timer);
  }, [playing, at, ticks]);

  if (ticks.length === 0 || !target) return null;
  const color = laneColor(target);
  const current = at >= 0 ? ticks[at] : undefined;
  const move = (d: 1 | -1) => {
    const t = ticks[Math.min(ticks.length - 1, Math.max(0, (at === -1 ? ticks.length : at) + d))];
    if (t) goTo(t);
  };

  return (
    <div className="flex h-11 shrink-0 items-center gap-3 border-t border-line bg-panel/80 px-3" role="group" aria-label={`Time travel on ${target}`}>
      <span className="flex shrink-0 items-center gap-1.5 text-2xs text-fg-3">
        <History size={12} strokeWidth={1.75} aria-hidden="true" />
        Time travel
        <span className="font-mono" style={{ color }}>
          {target}
        </span>
      </span>
      <div className="flex shrink-0 items-center gap-1">
        <button type="button" className="ctl ctl-icon h-6 w-6" onClick={() => move(-1)} aria-label="Previous checkpoint" title="Previous checkpoint (K)">
          <SkipBack {...ICON} size={12} />
        </button>
        <button type="button" className={`ctl ctl-icon h-6 w-6 ${playing ? "border-branch/60 text-branch" : ""}`} onClick={() => setPlaying(!playing)} aria-label={playing ? "Pause replay" : "Replay branch history"} aria-pressed={playing}>
          {playing ? <Pause {...ICON} size={12} /> : <Play {...ICON} size={12} />}
        </button>
        <button type="button" className="ctl ctl-icon h-6 w-6" onClick={() => move(1)} aria-label="Next checkpoint" title="Next checkpoint (J)">
          <SkipForward {...ICON} size={12} />
        </button>
      </div>
      <ol className="relative flex h-full min-w-0 flex-1 items-center gap-[3px]" aria-label="Checkpoints, oldest first">
        <span className="absolute inset-x-0 top-1/2 h-px -translate-y-1/2 bg-line" aria-hidden="true" />
        {at >= 0 && (
          <span
            className="absolute left-0 top-1/2 h-px -translate-y-1/2 transition-[width] duration-300"
            style={{ width: `${((at + 0.5) / ticks.length) * 100}%`, background: color, boxShadow: `0 0 8px ${color}` }}
            aria-hidden="true"
          />
        )}
        {ticks.map((t, i) => {
          const tone = TONE_COLOR[t.node.tone];
          const isAt = i === at;
          const past = at >= 0 && i <= at;
          return (
            <li key={t.id} className="relative flex h-full flex-1 items-center justify-center">
              <button
                type="button"
                onClick={() => goTo(t)}
                aria-label={`Step ${t.seq}, ${shortHash(t.id)}, ${TONE_LABEL[t.node.tone]}`}
                aria-current={isAt ? "step" : undefined}
                title={`#${t.seq} ${shortHash(t.id)} · ${t.node.summary?.action_target ?? t.node.summary?.kind ?? ""}`}
                className="group flex h-full w-full items-center justify-center"
              >
                <span
                  className="block rounded-full transition-all duration-200 group-hover:h-4"
                  style={{
                    width: isAt ? 10 : 4,
                    height: isAt ? 10 : 12,
                    background: past || isAt ? tone : `color-mix(in srgb, ${tone} 45%, var(--bg-elevated))`,
                    boxShadow: isAt ? `0 0 0 3px var(--bg-panel), 0 0 0 4px ${tone}, 0 0 16px ${tone}` : past ? `0 0 6px ${tone}` : undefined,
                  }}
                />
              </button>
            </li>
          );
        })}
      </ol>
      <span className="tnum w-[120px] shrink-0 text-right font-mono text-2xs text-fg-2">
        {current ? (
          <>
            step <span className="text-fg">{current.seq}</span> · {at + 1}/{ticks.length}
          </>
        ) : (
          <>{ticks.length} checkpoints</>
        )}
      </span>
    </div>
  );
}
