import { ShieldBan, ShieldCheck } from "lucide-react";
import type { FvEvent, PolicyDecision } from "../../api/types";
import { eventData } from "../../api/types";
import { categoryOf, summarize } from "../../lib/events";
import { fmtClock, fmtDuration, shortHash } from "../../lib/format";
import type { StepTrace } from "../../lib/steps";
import { Empty, Section } from "./Empty";

const EFFECT_COLOR: Record<PolicyDecision["effect"], string> = {
  allow: "var(--semantic-commit)",
  stage: "var(--semantic-staged)",
  require_approval: "var(--semantic-staged)",
  deny: "var(--accent-signal)",
};

type LooseDecision = Pick<PolicyDecision, "effect" | "surface" | "rule_id" | "reason"> & { findings?: PolicyDecision["findings"] };

function asDecision(value: unknown): LooseDecision | null {
  if (typeof value !== "object" || value === null) return null;
  const d = value as Record<string, unknown>;
  if (typeof d.effect !== "string" || typeof d.rule_id !== "string") return null;
  return d as unknown as LooseDecision;
}

/** Decisions from the node detail, or (for attempts, which have no node) from policy.decided events. */
function decisionsOf(decisions: readonly PolicyDecision[] | null, trace: StepTrace | null): LooseDecision[] {
  if (decisions) return [...decisions];
  return (trace?.events ?? []).map((e) => asDecision(eventData(e, "policy.decided")?.decision)).filter((d): d is LooseDecision => d !== null);
}

function Decision({ d }: { d: LooseDecision }) {
  const color = EFFECT_COLOR[d.effect] ?? "var(--text-secondary)";
  return (
    <li className="py-1.5">
      <div className="flex items-center gap-2">
        <span className="badge h-4 px-1 font-semibold" style={{ color, borderColor: `color-mix(in srgb, ${color} 45%, transparent)` }}>
          {d.effect.replace("_", " ")}
        </span>
        <span className="font-mono text-2xs text-fg-3">{d.surface}</span>
        <span className="truncate font-mono text-2xs text-fg-2" title={d.rule_id}>
          {d.rule_id}
        </span>
      </div>
      <p className="mt-0.5 text-xs text-fg-2">{d.reason}</p>
      {d.findings && d.findings.length > 0 && (
        <ul className="mt-1 space-y-0.5">
          {d.findings.map((f) => (
            <li key={`${f.fingerprint}-${f.location}`} className="font-mono text-2xs text-signal">
              {f.fingerprint} · {f.rule_id} · {f.location} · {f.encoding}
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}

function ProcRun({ started, exited }: { started: FvEvent | undefined; exited: FvEvent | undefined }) {
  const s = started ? eventData(started, "proc.started") : null;
  const x = exited ? eventData(exited, "proc.exited") : null;
  const failed = x && (x.exit_code !== 0 || x.timed_out);
  return (
    <div className="space-y-1.5">
      {s && (
        <pre className="overflow-x-auto whitespace-pre-wrap break-all rounded-xs border border-line bg-canvas px-2 py-1.5 font-mono text-xs text-fg">
          <span className="select-none text-fg-3">$ </span>
          {s.argv_normalized}
        </pre>
      )}
      {x && (
        <dl className="tnum grid grid-cols-[72px_1fr] gap-x-3 gap-y-0.5 font-mono text-2xs">
          <dt className="text-fg-3">exit</dt>
          <dd style={{ color: failed ? "var(--semantic-staged)" : "var(--text-primary)" }}>
            {x.exit_code ?? "—"}
            {x.timed_out && " (timed out)"}
          </dd>
          <dt className="text-fg-3">duration</dt>
          <dd className="text-fg-2">{fmtDuration(x.duration_ms)}</dd>
          {s && (
            <>
              <dt className="text-fg-3">cwd</dt>
              <dd className="text-fg-2">{s.cwd_rel || "."}</dd>
            </>
          )}
          <dt className="text-fg-3">stdout</dt>
          <dd className="text-fg-2">{x.stdout_blob ? shortHash(x.stdout_blob, 16) : "empty"}</dd>
          <dt className="text-fg-3">stderr</dt>
          <dd className="text-fg-2">{x.stderr_blob ? shortHash(x.stderr_blob, 16) : "empty"}</dd>
          {x.truncated && (
            <>
              <dt className="text-fg-3">note</dt>
              <dd className="text-staged">output truncated</dd>
            </>
          )}
        </dl>
      )}
    </div>
  );
}

export function ShieldTab({ decisions, trace }: { decisions: readonly PolicyDecision[] | null; trace: StepTrace | null }) {
  const ds = decisionsOf(decisions, trace);
  const events = trace?.events ?? [];
  const secrets = events.filter((e) => e.type === "secret.detected");
  const procStarts = events.filter((e) => e.type === "proc.started");
  const procExits = events.filter((e) => e.type === "proc.exited");
  const reads = events.filter((e) => e.type === "http.read");
  if (ds.length === 0 && events.length === 0) return <Empty title="No policy activity" body="No decisions or step telemetry are recorded for this checkpoint." />;

  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      {secrets.length > 0 && (
        <Section title="Secret shield" meta={`${secrets.length} detection${secrets.length === 1 ? "" : "s"}`}>
          <ul className="space-y-2">
            {secrets.map((e) => {
              const d = eventData(e, "secret.detected");
              if (!d) return null;
              const f = d.finding;
              const text = (v: unknown) => (typeof v === "string" ? v : "");
              return (
                <li key={e.event_id} className="rounded-sm border border-signal/50 bg-signal-tint px-3 py-2">
                  <div className="flex items-center gap-2 text-xs font-medium text-signal">
                    <ShieldBan size={13} strokeWidth={1.5} aria-hidden="true" />
                    {d.action_taken === "block" ? "Blocked" : d.action_taken === "redact" ? "Redacted" : "Warned"} on {d.surface}
                    {d.canary && <span className="badge h-4 border-signal/60 px-1 text-signal">canary</span>}
                    <span className="tnum ml-auto font-mono text-2xs text-fg-3">{fmtClock(e.ts)}</span>
                  </div>
                  <div className="mt-1 font-mono text-2xs text-fg-2">
                    {text(f.fingerprint)} · {text(f.rule_id)} · {text(f.location)} · {text(f.encoding)}
                  </div>
                  {d.canary && <p className="mt-1 text-2xs text-fg-2">The process only ever held a placeholder. Seeing it on egress confirms an exfiltration attempt.</p>}
                </li>
              );
            })}
          </ul>
        </Section>
      )}
      <Section title="Policy decisions" meta={String(ds.length)}>
        {ds.length === 0 ? (
          <p className="text-xs text-fg-3">None recorded.</p>
        ) : (
          <ul className="divide-y divide-line">
            {ds.map((d, i) => (
              <Decision key={i} d={d} />
            ))}
          </ul>
        )}
      </Section>
      {procStarts.length + procExits.length > 0 && (
        <Section title="Process" meta={`${procStarts.length} run${procStarts.length === 1 ? "" : "s"}`}>
          <div className="space-y-3">
            {Array.from({ length: Math.max(procStarts.length, procExits.length) }, (_, i) => (
              <ProcRun key={i} started={procStarts[i]} exited={procExits[i]} />
            ))}
          </div>
        </Section>
      )}
      {reads.length > 0 && (
        <Section title="HTTP reads" meta={String(reads.length)}>
          <ul className="space-y-0.5 font-mono text-2xs text-fg-2">
            {reads.map((e) => (
              <li key={e.event_id} className="truncate">
                {summarize(e)}
              </li>
            ))}
          </ul>
        </Section>
      )}
      {events.length > 0 && (
        <Section title="Step trace" meta={`${events.length} events`}>
          <ol className="space-y-0.5">
            {events.map((e) => (
              <li key={e.event_id} className="grid grid-cols-[84px_132px_1fr] gap-2 font-mono text-2xs">
                <span className="tnum text-fg-3">{fmtClock(e.ts)}</span>
                <span className={e.severity === "critical" ? "text-signal" : e.severity === "warn" ? "text-staged" : categoryOf(e.type) === "shield" ? "text-signal" : "text-fg-2"}>{e.type}</span>
                <span className="truncate text-fg-3" title={summarize(e)}>
                  {summarize(e)}
                </span>
              </li>
            ))}
          </ol>
        </Section>
      )}
      {secrets.length === 0 && ds.every((d) => d.effect !== "deny") && (
        <div className="flex items-center gap-2 px-4 py-3 text-xs text-fg-3">
          <ShieldCheck size={13} strokeWidth={1.5} className="text-commit" aria-hidden="true" />
          No secret findings for this step.
        </div>
      )}
    </div>
  );
}
