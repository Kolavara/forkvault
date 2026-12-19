// Safety posture: the one-glance answer to "what did the vault stop, and is the live world intact?"
// Pure derivation over telemetry + the DAG (no new server contract), so it is unit-testable.
import type { DagView, FvEvent } from "../api/types";
import { committedSet } from "./graph";
import type { StepIndex } from "./steps";

export type Posture = "sealed" | "committed" | "attention" | "breach";

export interface SafetySummary {
  posture: Posture;
  blocked: number; // denied or aborted steps (dead-end attempts, never checkpoints)
  secrets: number; // secret.detected events (each is a value the shield kept off the wire)
  heldIntents: number; // staged HTTP intents on uncommitted checkpoints: queued, not sent
  flushed: number; // intents delivered by a commit
  commits: number; // commit.completed events: the only legitimate live mutations
  integrity: number; // integrity.violation events: quarantined branches
  pendingApprovals: number;
  checkpoints: number;
}

export const POSTURE_LABEL: Record<Posture, string> = {
  sealed: "Live world sealed",
  committed: "Commits applied",
  attention: "Needs a human",
  breach: "Integrity alert",
};

export const POSTURE_DETAIL: Record<Posture, string> = {
  sealed: "Nothing has touched the live project, databases, or network.",
  committed: "Only reviewed commits have reached the live world.",
  attention: "An agent is waiting on an approval or a partial commit.",
  breach: "A CAS object failed re-hashing. The branch is quarantined.",
};

function countType(events: readonly FvEvent[], type: string): number {
  let n = 0;
  for (const e of events) if (e.type === type) n++;
  return n;
}

export function safetySummary(
  dag: DagView | null,
  events: readonly FvEvent[],
  index: Pick<StepIndex, "attempts" | "intentState" | "partialBranches">,
  pendingApprovals: number,
): SafetySummary {
  const committed = dag ? committedSet(dag) : new Set<string>();
  let heldIntents = 0;
  let checkpoints = 0;
  for (const n of dag?.nodes ?? []) {
    if (n.kind !== "root") checkpoints++;
    if (!committed.has(n.node_id)) heldIntents += n.intents_added;
  }
  const flushed = [...index.intentState.values()].filter((s) => s === "flushed").length;
  const commits = countType(events, "commit.completed");
  const integrity = countType(events, "integrity.violation");
  let posture: Posture = commits > 0 ? "committed" : "sealed";
  if (pendingApprovals > 0 || index.partialBranches.size > 0) posture = "attention";
  if (integrity > 0) posture = "breach";
  return {
    posture,
    blocked: index.attempts.length,
    secrets: countType(events, "secret.detected"),
    heldIntents,
    flushed,
    commits,
    integrity,
    pendingApprovals,
    checkpoints,
  };
}
