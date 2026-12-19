// One-line, human-readable summaries of telemetry events (console rows, Shield tab).
import type { FvEvent } from "../api/types";
import { eventData } from "../api/types";
import { fmtCount, fmtDuration, fmtUsd, shortHash, splitUrl } from "./format";

export type Category = "step" | "policy" | "shield" | "http" | "commit" | "budget" | "branch" | "run";

export function categoryOf(type: string): Category {
  if (type.startsWith("secret.") || type === "integrity.violation") return "shield";
  if (type.startsWith("policy.") || type.startsWith("approval.") || type === "step.denied") return "policy";
  if (type.startsWith("http.")) return "http";
  if (type.startsWith("commit.") || type === "drift.detected") return "commit";
  if (type.startsWith("budget.")) return "budget";
  if (type.startsWith("branch.")) return "branch";
  if (type.startsWith("run.")) return "run";
  return "step";
}

function str(value: unknown): string {
  return typeof value === "string" ? value : value === null || value === undefined ? "" : JSON.stringify(value);
}

type Summarizer = (e: FvEvent) => string;

const SUMMARY: Record<string, Summarizer> = {
  "run.started": (e) => `policy ${shortHash(str(eventData(e, "run.started")?.policy_digest))}`,
  "run.finished": (e) => str(eventData(e, "run.finished")?.status),
  "step.started": (e) => {
    const a = eventData(e, "step.started")?.action;
    return a ? `${str(a.kind)} ${str(a.target)}` : "";
  },
  "action.intercepted": (e) => `via ${eventData(e, "action.intercepted")?.adapter ?? "?"}`,
  "policy.decided": (e) => {
    const d = eventData(e, "policy.decided")?.decision;
    return d ? `${str(d.effect)} · ${str(d.surface)} · ${str(d.rule_id)}` : "";
  },
  "step.denied": (e) => {
    const d = eventData(e, "step.denied");
    return d ? `${d.code} ${d.reason}` : "";
  },
  "step.aborted": (e) => {
    const d = eventData(e, "step.aborted");
    return d ? `${d.code} ${d.reason}` : "";
  },
  "fs.delta": (e) => `${eventData(e, "fs.delta")?.deltas.length ?? 0} file change(s)`,
  "db.delta": (e) => {
    const d = eventData(e, "db.delta");
    return d ? `${d.deltas.length} row change(s) in ${d.db}: ${d.tables_touched.join(", ")}` : "";
  },
  "checkpoint.created": (e) => {
    const d = eventData(e, "checkpoint.created");
    return d ? `fs ${d.counts.fs ?? 0} · db ${d.counts.db ?? 0} · http ${d.counts.intents ?? 0} · ${d.outcome}` : "";
  },
  "branch.forked": (e) => {
    const d = eventData(e, "branch.forked");
    return d ? `${d.new_branch} from ${shortHash(d.from_node)}` : "";
  },
  "branch.rolled_back": (e) => {
    const d = eventData(e, "branch.rolled_back");
    return d ? `${shortHash(d.from_node)} → ${shortHash(d.to_node)}, ${d.discarded_intents.length} intent(s) discarded` : "";
  },
  "branch.status_changed": (e) => {
    const d = eventData(e, "branch.status_changed");
    return d ? `${d.from} → ${d.to}` : "";
  },
  "proc.started": (e) => eventData(e, "proc.started")?.argv_normalized ?? "",
  "proc.exited": (e) => {
    const d = eventData(e, "proc.exited");
    return d ? `exit ${d.exit_code ?? "—"} in ${fmtDuration(d.duration_ms)}${d.timed_out ? " (timed out)" : ""}` : "";
  },
  "secret.detected": (e) => {
    const d = eventData(e, "secret.detected");
    return d ? `${d.action_taken} · ${str(d.finding.rule_id)} in ${str(d.finding.location)} ${str(d.finding.fingerprint)}${d.canary ? " · canary" : ""}` : "";
  },
  "http.read": (e) => {
    const d = eventData(e, "http.read");
    return d ? `${d.method} ${splitUrl(d.url).origin}${splitUrl(d.url).path} → ${d.status} (${d.mode})` : "";
  },
  "http.intent.staged": (e) => {
    const d = eventData(e, "http.intent.staged");
    const i = d?.intent;
    return d && i ? `${str(i.method)} ${str(i.url)} · agent saw ${d.synthetic_status}` : "";
  },
  "approval.requested": (e) => eventData(e, "approval.requested")?.subject ?? "",
  "approval.resolved": (e) => {
    const d = eventData(e, "approval.resolved");
    return d ? `${d.approved ? "approved" : "rejected"} by ${d.by}` : "";
  },
  "budget.updated": (e) => {
    const spent = eventData(e, "budget.updated")?.spent;
    return spent ? `${fmtUsd(str(spent.usd))} · ${fmtCount(Number(spent.steps ?? 0))} steps` : "";
  },
  "budget.exceeded": (e) => {
    const d = eventData(e, "budget.exceeded");
    return d ? `${d.cap}: ${str(d.attempted)} > ${str(d.limit)}` : "";
  },
  "drift.detected": (e) => {
    const d = eventData(e, "drift.detected");
    return d ? `${d.surface}: ${d.paths_or_tables.join(", ")}` : "";
  },
  "commit.prepared": (e) => {
    const p = eventData(e, "commit.prepared")?.plan;
    return p ? `plan fs ${p.fs ?? 0} · db ${p.db ?? 0} · http ${p.intents ?? 0}` : "";
  },
  "commit.intent_flushed": (e) => {
    const d = eventData(e, "commit.intent_flushed");
    return d ? `${shortHash(d.intent_id)} → ${d.status ?? "no response"} ${d.ok ? "ok" : "failed"}` : "";
  },
  "commit.completed": (e) => `new baseline ${shortHash(eventData(e, "commit.completed")?.new_baseline)}`,
  "commit.failed": (e) => {
    const d = eventData(e, "commit.failed");
    return d ? `${d.code} ${d.reason}` : "";
  },
  "commit.partial": (e) => {
    const d = eventData(e, "commit.partial");
    return d ? `${d.flushed.length} flushed, ${d.pending.length} pending: run Recover` : "";
  },
  "integrity.violation": (e) => `object ${shortHash(eventData(e, "integrity.violation")?.object_id)}`,
};

/** Never throws: a frame whose payload does not match its type (a newer or buggy producer) gets an
 *  empty summary instead of taking down the console. Consumers ignore what they do not understand. */
export function summarize(e: FvEvent): string {
  try {
    return SUMMARY[e.type]?.(e) ?? "";
  } catch (error) {
    if (error instanceof TypeError) return "";
    throw error;
  }
}
