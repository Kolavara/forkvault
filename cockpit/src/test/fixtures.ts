// Real payloads captured from `examples/cockpit_demo.py` (REST + the WS backlog). They pin the
// UI to the actual backend contract rather than to hand-written shapes. No secret values: the
// demo's fake credentials never leave the CAS (I-10); a test below asserts that too.
import type { DagView, DiffResponse, FvEvent, NodeDetail, StatusResponse } from "../api/types";
import approvalsJson from "./fixtures/approvals.json";
import dagJson from "./fixtures/dag.json";
import diffJson from "./fixtures/diff.json";
import eventsJson from "./fixtures/events.json";
import nodesJson from "./fixtures/nodes.json";
import statusJson from "./fixtures/status.json";

export const dag = dagJson as unknown as DagView;
export const events = eventsJson as unknown as FvEvent[];
export const status = statusJson as unknown as StatusResponse;
export const approvals = (approvalsJson).approvals;
export const nodes = nodesJson as unknown as { fs: NodeDetail; db: NodeDetail; http: NodeDetail };
export const diff = diffJson as unknown as DiffResponse;

export function head(branch: string): string {
  const b = dag.branches.find((x) => x.name === branch);
  if (!b) throw new Error(`no branch ${branch}`);
  return b.head;
}

/** A minimal JSON Response for fetch stubs. */
export function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}
