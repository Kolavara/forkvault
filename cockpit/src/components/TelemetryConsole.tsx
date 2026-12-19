import { ArrowDown, ChevronDown, SquareTerminal } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import type { FvEvent } from "../api/types";
import { categoryOf, summarize, type Category } from "../lib/events";
import { fmtClock, shortHash } from "../lib/format";
import { attemptId } from "../lib/graph";
import { useStepIndex } from "../state/derived";
import { stage } from "../state/stage";
import { select, toggleConsole, useCockpit } from "../state/store";
import { ICON } from "../lib/icon";

const FILTERS: { id: Category | "all"; label: string }[] = [
  { id: "all", label: "All" },
  { id: "step", label: "Steps" },
  { id: "policy", label: "Policy" },
  { id: "shield", label: "Shield" },
  { id: "http", label: "HTTP" },
  { id: "commit", label: "Commit" },
  { id: "budget", label: "Budget" },
  { id: "branch", label: "Branch" },
];

const SEVERITY_COLOR: Record<FvEvent["severity"], string> = {
  debug: "var(--text-muted)",
  info: "var(--text-secondary)",
  warn: "var(--semantic-staged)",
  critical: "var(--accent-signal)",
};

const MAX_ROWS = 600;

export function TelemetryConsole() {
  const open = useCockpit((s) => s.consoleOpen);
  const events = useCockpit((s) => s.events);
  const { attempts } = useStepIndex();
  const [filter, setFilter] = useState<Category | "all">("all");
  const [alertsOnly, setAlertsOnly] = useState(false);
  const [follow, setFollow] = useState(true);
  const scroller = useRef<HTMLDivElement>(null);

  const rows = useMemo(() => {
    const out = events.filter((e) => (filter === "all" || categoryOf(e.type) === filter) && (!alertsOnly || e.severity === "warn" || e.severity === "critical"));
    return out.slice(-MAX_ROWS);
  }, [events, filter, alertsOnly]);
  const attemptByEvent = useMemo(() => {
    const m = new Map<string, string>();
    for (const a of attempts) for (const e of a.trace.events) m.set(e.event_id, attemptId(a));
    return m;
  }, [attempts]);
  const counts = useMemo(() => ({ warn: events.filter((e) => e.severity === "warn").length, critical: events.filter((e) => e.severity === "critical").length }), [events]);
  const last = events.at(-1);

  useEffect(() => {
    const el = scroller.current;
    if (open && follow && el) el.scrollTop = el.scrollHeight;
  }, [rows, open, follow]);

  const onScroll = () => {
    const el = scroller.current;
    if (el) setFollow(el.scrollHeight - el.scrollTop - el.clientHeight < 24);
  };

  const focus = (e: FvEvent) => {
    const attempt = attemptByEvent.get(e.event_id);
    const id = e.node_id ?? attempt;
    if (!id) return;
    select(attempt && !e.node_id ? { kind: "attempt", id } : { kind: "node", id });
    stage().focus(id);
  };

  return (
    <section className="shrink-0 border-t border-line bg-panel" aria-label="Telemetry console">
      <div className="flex h-7 items-center gap-3 px-2">
        <button type="button" className="flex h-6 items-center gap-1.5 rounded-xs px-1.5 text-xs text-fg-2 hover:bg-hover hover:text-fg" onClick={toggleConsole} aria-expanded={open} title="Toggle console (`)">
          <SquareTerminal {...ICON} size={13} />
          Telemetry
          <ChevronDown {...ICON} size={12} className={`transition-transform ${open ? "" : "rotate-180"}`} />
        </button>
        <span className="tnum font-mono text-2xs text-fg-3">{events.length} events</span>
        {counts.critical > 0 && <span className="tnum font-mono text-2xs text-signal">{counts.critical} critical</span>}
        {counts.warn > 0 && <span className="tnum font-mono text-2xs text-staged">{counts.warn} warn</span>}
        {!open && last && (
          <span className="min-w-0 flex-1 truncate font-mono text-2xs text-fg-3">
            <span className="text-fg-2">{last.type}</span> {summarize(last)}
          </span>
        )}
        {open && (
          <div className="ml-auto flex items-center gap-1" role="group" aria-label="Filter events">
            {FILTERS.map((f) => (
              <button
                key={f.id}
                type="button"
                aria-pressed={filter === f.id}
                className={`h-5 rounded-xs border px-1.5 text-2xs ${filter === f.id ? "border-line-strong bg-elevated text-fg" : "border-transparent text-fg-3 hover:text-fg-2"}`}
                onClick={() => setFilter(f.id)}
              >
                {f.label}
              </button>
            ))}
            <span className="mx-1 h-3 w-px bg-line" aria-hidden="true" />
            <button type="button" aria-pressed={alertsOnly} className={`h-5 rounded-xs border px-1.5 text-2xs ${alertsOnly ? "border-staged/60 text-staged" : "border-transparent text-fg-3 hover:text-fg-2"}`} onClick={() => setAlertsOnly((v) => !v)}>
              Warn+
            </button>
          </div>
        )}
      </div>
      {open && (
        <div className="relative">
          <div ref={scroller} onScroll={onScroll} className="h-[220px] overflow-y-auto border-t border-line font-mono text-2xs" role="log" aria-live="off">
            {rows.length === 0 && <div className="px-3 py-4 text-fg-3">No events match.</div>}
            {rows.map((e) => {
              const target = e.node_id ?? attemptByEvent.get(e.event_id);
              return (
                <div key={e.event_id} className={`grid grid-cols-[84px_10px_150px_70px_64px_1fr] items-center gap-2 px-3 leading-5 ${target ? "cursor-pointer hover:bg-hover" : ""}`} onClick={() => focus(e)}>
                  <span className="tnum text-fg-3">{fmtClock(e.ts)}</span>
                  <span className="h-1.5 w-1.5" style={{ background: SEVERITY_COLOR[e.severity] }} title={e.severity} />
                  <span className="truncate" style={{ color: e.severity === "critical" ? "var(--accent-signal)" : e.severity === "warn" ? "var(--semantic-staged)" : "var(--text-primary)" }}>
                    {e.type}
                  </span>
                  <span className="truncate text-fg-2">{e.branch ?? "—"}</span>
                  <span className="truncate text-fg-3">{e.node_id ? shortHash(e.node_id) : e.step_seq !== null ? `step ${e.step_seq}` : ""}</span>
                  <span className="truncate text-fg-2" title={summarize(e)}>
                    {summarize(e)}
                  </span>
                </div>
              );
            })}
          </div>
          {!follow && (
            <button type="button" className="ctl absolute bottom-2 right-4 h-6 text-2xs" onClick={() => setFollow(true)}>
              <ArrowDown {...ICON} size={12} />
              Latest
            </button>
          )}
        </div>
      )}
    </section>
  );
}
