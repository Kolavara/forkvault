// Groups telemetry into step instances (ARCHITECTURE §7, §12) so the UI can attach process runs,
// secret findings, and denials to the checkpoint they belong to. A denied or aborted step has no
// node: it becomes an *attempt* (rendered as a dead-end stub, never as a fake checkpoint).
import type { FvEvent, NodeSummary } from "../api/types";
import { eventData } from "../api/types";

export interface StepTrace {
  key: string; // run|branch|step_seq|ordinal — unique per step instance
  runId: string;
  branch: string;
  stepSeq: number;
  events: FvEvent[];
  nodeId: string | null;
  end: "checkpoint" | "denied" | "aborted" | "open";
  ts: string;
}

export interface Attempt {
  key: string;
  trace: StepTrace;
  branch: string;
  stepSeq: number;
  code: string;
  reason: string;
  ruleId: string | null;
  kind: "denied" | "aborted";
  action: { kind: string; target: string } | null;
  secret: boolean; // a secret.detected event belongs to this attempt
  critical: boolean;
  ts: string;
}

export interface StepIndex {
  byNode: Map<string, StepTrace>;
  attempts: Attempt[];
  intentState: Map<string, "flushed" | "failed">;
  partialBranches: Set<string>; // branches whose last commit event is commit.partial
  latestBudget: FvEvent | null;
}

function actionOf(trace: StepTrace): Attempt["action"] {
  for (const e of trace.events) {
    const started = eventData(e, "step.started");
    const action = started?.action;
    if (action && typeof action.kind === "string" && typeof action.target === "string") {
      return { kind: action.kind, target: action.target };
    }
  }
  return null;
}

function toAttempt(trace: StepTrace): Attempt | null {
  const last = [...trace.events].reverse().find((e) => e.type === "step.denied" || e.type === "step.aborted");
  if (!last) return null;
  const denied = eventData(last, "step.denied");
  const aborted = eventData(last, "step.aborted");
  return {
    key: trace.key,
    trace,
    branch: trace.branch,
    stepSeq: trace.stepSeq,
    code: denied?.code ?? aborted?.code ?? "",
    reason: denied?.reason ?? aborted?.reason ?? "",
    ruleId: denied?.rule_id ?? null,
    kind: denied ? "denied" : "aborted",
    action: actionOf(trace),
    secret: trace.events.some((e) => e.type === "secret.detected"),
    critical: trace.events.some((e) => e.severity === "critical"),
    ts: last.ts,
  };
}

export function indexSteps(events: readonly FvEvent[]): StepIndex {
  const current = new Map<string, StepTrace>();
  const ordinals = new Map<string, number>();
  const traces: StepTrace[] = [];
  const intentState = new Map<string, "flushed" | "failed">();
  const lastCommit = new Map<string, string>();
  let latestBudget: FvEvent | null = null;

  for (const e of events) {
    if (e.type === "budget.updated") latestBudget = e;
    const flushed = eventData(e, "commit.intent_flushed");
    if (flushed) intentState.set(flushed.intent_id, flushed.ok ? "flushed" : "failed");
    if (e.branch && e.type.startsWith("commit.") && e.type !== "commit.intent_flushed") lastCommit.set(e.branch, e.type);

    if (e.branch === null || e.step_seq === null) continue;
    const base = `${e.run_id}|${e.branch}|${e.step_seq}`;
    let trace = current.get(base);
    if (!trace || e.type === "step.started") {
      const ordinal = (ordinals.get(base) ?? 0) + 1;
      ordinals.set(base, ordinal);
      trace = { key: `${base}|${ordinal}`, runId: e.run_id, branch: e.branch, stepSeq: e.step_seq, events: [], nodeId: null, end: "open", ts: e.ts };
      current.set(base, trace);
      traces.push(trace);
    }
    trace.events.push(e);
    if (e.type === "checkpoint.created" && e.node_id) {
      trace.nodeId = e.node_id;
      trace.end = "checkpoint";
    } else if (e.type === "step.denied") trace.end = "denied";
    else if (e.type === "step.aborted") trace.end = "aborted";
  }

  const byNode = new Map<string, StepTrace>();
  const attempts: Attempt[] = [];
  for (const t of traces) {
    if (t.end === "checkpoint" && t.nodeId) byNode.set(t.nodeId, t);
    else if (t.end === "denied" || t.end === "aborted") {
      const attempt = toAttempt(t);
      if (attempt) attempts.push(attempt);
    }
  }
  const partialBranches = new Set([...lastCommit].filter(([, type]) => type === "commit.partial").map(([b]) => b));
  return { byNode, attempts, intentState, partialBranches, latestBudget };
}

/**
 * The checkpoint an attempt was made from: the node at `stepSeq - 1` on its branch's lineage.
 * Prefers the newest such node created no later than the attempt, then walks from the head.
 */
export function attemptParent(
  attempt: Attempt,
  nodes: readonly NodeSummary[],
  branchHead: string | undefined,
): string | null {
  const want = attempt.stepSeq - 1;
  const onBranch = nodes
    .filter((n) => n.seq === want && n.branch_at_creation === attempt.branch && (!n.created_at || n.created_at <= attempt.ts))
    .sort((a, b) => (a.created_at ?? "").localeCompare(b.created_at ?? ""));
  const candidate = onBranch.at(-1);
  if (candidate) return candidate.node_id;
  const byId = new Map(nodes.map((n) => [n.node_id, n]));
  let cursor = branchHead ? byId.get(branchHead) : undefined;
  while (cursor && cursor.seq > want && cursor.parent) cursor = byId.get(cursor.parent);
  return cursor?.node_id ?? branchHead ?? null;
}
