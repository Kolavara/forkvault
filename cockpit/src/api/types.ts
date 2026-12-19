// Readable aliases over the generated contract types (never hand-written shapes).
import type { components } from "./generated/openapi";
import type { EventEnvelope, ForkVaultEventCatalog } from "./generated/events";

type S = components["schemas"];

export type Health = S["Health"];
export type StatusResponse = S["StatusResponse"];
export type PolicySummary = S["PolicySummary"];
export type BudgetLedger = S["BudgetLedger"];
export type DagView = S["DagView"];
export type DagEdge = S["DagEdge"];
export type NodeSummary = S["NodeSummary"];
export type BranchSummary = S["BranchSummary"];
export type BranchStatus = BranchSummary["status"];
export type Branch = S["Branch"];
export type NodeDetail = S["NodeDetail"];
export type DiffResponse = S["DiffResponse"];
export type Comparison = S["Comparison"];
export type FileDelta = S["FileDelta"];
export type DbDelta = S["DbDelta"];
export type DbValue = DbDelta["pk"][string];
export type IntentEntry = S["IntentEntry"];
export type HttpIntent = S["HttpIntent"];
export type PolicyDecision = S["PolicyDecision"];
export type SecretFinding = S["SecretFinding"];
export type PendingApproval = S["PendingApproval"];
export type ApprovalDecisionRequest = S["ApprovalDecisionRequest"];
export type ApprovalDecisionResponse = S["ApprovalDecisionResponse"];
export type ForkRequest = S["ForkRequest"];
export type CommitResponse = S["CommitResponse"];
export type RecoverResponse = S["RecoverResponse"];
export type ErrorResponse = S["ErrorResponse"];

export type FvEvent = EventEnvelope;
export type EventDataMap = ForkVaultEventCatalog["data"];
export type EventType = keyof EventDataMap;

/** Narrow an event's `data` by its `type` (consumers must ignore unknown types: §12). */
export function eventData<T extends EventType>(event: FvEvent, type: T): EventDataMap[T] | null {
  return event.type === type ? (event.data as unknown as EventDataMap[T]) : null;
}
