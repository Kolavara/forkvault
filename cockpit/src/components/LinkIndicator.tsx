import { useCockpit } from "../state/store";

const LABEL = { connecting: "Connecting", live: "Live", retrying: "Reconnecting", unauthorized: "Locked", forbidden: "Refused" } as const;

/** WebSocket heartbeat: the square blinks once per received batch (not on a timer). */
export function LinkIndicator() {
  const link = useCockpit((s) => s.link);
  const lastEventAt = useCockpit((s) => s.lastEventAt);
  const count = useCockpit((s) => s.events.length);
  const color = link === "live" ? "var(--semantic-commit)" : link === "retrying" || link === "connecting" ? "var(--semantic-staged)" : "var(--accent-signal)";
  return (
    <div className="flex items-center gap-2 text-xs text-fg-2" role="status" aria-live="polite" title={`${count} events received`}>
      <span className="relative inline-flex h-2 w-2" aria-hidden="true">
        <span key={lastEventAt ?? 0} className="fv-blink absolute inset-0 rounded-full" style={{ background: color }} />
        <span className="absolute inset-0 rounded-full" style={{ background: color, boxShadow: `0 0 8px ${color}` }} />
      </span>
      {LABEL[link]}
    </div>
  );
}
