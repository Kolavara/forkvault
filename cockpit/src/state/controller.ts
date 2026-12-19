// Side effects: REST loads, the telemetry link, and branch operations. Components call these;
// nothing here renders.
import { ApiError, createClient, type ApiClient } from "../api/client";
import { clearToken, storeToken } from "../api/auth";
import { TelemetryLink } from "../api/telemetry";
import type { CommitResponse, FvEvent } from "../api/types";
import { clearResources } from "./resource";
import { EVENT_BUFFER, RECENT_MS, initialState, toast, useCockpit } from "./store";

const set = useCockpit.setState;
const get = useCockpit.getState;

let client: ApiClient | null = null;
let link: TelemetryLink | null = null;
let graphTimer: ReturnType<typeof setTimeout> | null = null;

const GRAPH_EVENTS = /^(checkpoint\.|branch\.|commit\.(completed|partial|failed)|integrity\.|secret\.detected|step\.(denied|aborted))/;
const APPROVAL_EVENTS = /^approval\./;

export function api(): ApiClient {
  if (!client) throw new ApiError(401, "FV-API-401", "not connected");
  return client;
}

export function connect(token: string, options: { fetchImpl?: typeof fetch; socketFactory?: (url: string) => WebSocket } = {}): void {
  disconnect();
  storeToken(token);
  client = createClient(token, options.fetchImpl);
  set({ token, gate: null, loadError: null });
  void refreshAll();
  link = new TelemetryLink(token, { onEvents: receive, onState: (state) => onLink(state) }, { socketFactory: options.socketFactory });
  link.start();
}

export function disconnect(): void {
  link?.stop();
  link = null;
  client = null;
  if (graphTimer) clearTimeout(graphTimer);
  graphTimer = null;
}

/** Token rejected (401 / WS 4401) or origin refused (4403): back to the gate. */
function lockOut(gate: "rejected" | "forbidden"): void {
  disconnect();
  clearToken();
  clearResources();
  set({ ...initialState, gate });
}

function onLink(state: ReturnType<typeof get>["link"]): void {
  if (state === "unauthorized") return lockOut("rejected");
  if (state === "forbidden") return lockOut("forbidden");
  const was = get().link;
  set({ link: state });
  if (state === "live" && was === "retrying") void refreshAll(); // catch up after a gap
}

function handleError(error: unknown, title: string): void {
  if (error instanceof ApiError && error.unauthorized) return lockOut("rejected");
  if (error instanceof ApiError) toast({ tone: "error", title, detail: error.message, code: error.code });
  else throw error;
}

export async function refreshAll(): Promise<void> {
  try {
    const c = api();
    const [status, dag, approvals] = await Promise.all([c.status(), c.dag(), c.approvals()]);
    const prev = get();
    set({
      status,
      dag,
      approvals,
      loadError: null,
      recent: markRecent(prev.dag?.nodes.map((n) => n.node_id) ?? null, dag.nodes.map((n) => n.node_id)),
      targetBranch: prev.targetBranch && status.branches.some((b) => b.name === prev.targetBranch) ? prev.targetBranch : status.active_branch,
      selection: prev.selection ?? { kind: "node", id: status.branches.find((b) => b.name === status.active_branch)?.head ?? dag.baseline },
    });
  } catch (error) {
    if (error instanceof ApiError && error.unauthorized) return lockOut("rejected");
    if (error instanceof ApiError) return set({ loadError: error });
    throw error;
  }
}

function markRecent(before: string[] | null, after: string[]): Record<string, number> {
  const recent = { ...get().recent };
  if (before === null) return recent; // first load: nothing is "new"
  const known = new Set(before);
  const now = Date.now();
  const fresh = after.filter((id) => !known.has(id));
  for (const id of fresh) recent[id] = now;
  if (fresh.length) {
    setTimeout(() => {
      const next = { ...get().recent };
      for (const id of fresh) delete next[id];
      set({ recent: next });
    }, RECENT_MS);
  }
  return recent;
}

async function refreshGraph(): Promise<void> {
  try {
    const c = api();
    const [status, dag] = await Promise.all([c.status(), c.dag()]);
    set({ status, dag, recent: markRecent(get().dag?.nodes.map((n) => n.node_id) ?? null, dag.nodes.map((n) => n.node_id)) });
  } catch (error) {
    handleError(error, "Could not refresh the DAG");
  }
}

async function refreshApprovals(): Promise<void> {
  try {
    set({ approvals: await api().approvals() });
  } catch (error) {
    handleError(error, "Could not load approvals");
  }
}

export function receive(batch: FvEvent[]): void {
  const events = get().events.concat(batch);
  set({ events: events.length > EVENT_BUFFER ? events.slice(-EVENT_BUFFER) : events, lastEventAt: Date.now() });
  if (batch.some((e) => GRAPH_EVENTS.test(e.type))) {
    graphTimer ??= setTimeout(() => {
      graphTimer = null;
      void refreshGraph();
    }, 150);
  }
  if (batch.some((e) => APPROVAL_EVENTS.test(e.type))) void refreshApprovals();
}

// ------------------------------------------------------------------ operations
export async function decide(id: string, approved: boolean): Promise<void> {
  try {
    await api().decide(id, approved);
    set((s) => ({ approvals: s.approvals.filter((a) => a.approval_id !== id) }));
    toast({ tone: approved ? "ok" : "info", title: approved ? "Approved" : "Denied", detail: "The waiting step resumes now." });
  } catch (error) {
    handleError(error, "Approval failed");
  }
  void refreshApprovals();
}

export async function fork(name: string, from: string): Promise<boolean> {
  try {
    const branch = await api().fork(name, from);
    toast({ tone: "ok", title: `Forked ${branch.name}`, detail: `at ${branch.head.slice(7, 15)}` });
    set({ targetBranch: branch.name });
    await refreshGraph();
    return true;
  } catch (error) {
    handleError(error, "Fork failed");
    return false;
  }
}

export async function rollback(branch: string, target: string): Promise<boolean> {
  try {
    const moved = await api().rollback(branch, target);
    toast({ tone: "ok", title: `Rolled back ${branch}`, detail: `head is now ${moved.head.slice(7, 15)}` });
    set({ selection: { kind: "node", id: moved.head } });
    await refreshGraph();
    return true;
  } catch (error) {
    handleError(error, "Rollback failed");
    return false;
  }
}

/** Commit errors are returned (the flight-check dialog shows them inline) rather than toasted. */
export async function commit(branch: string): Promise<CommitResponse | ApiError> {
  try {
    const result = await api().commit(branch, true);
    toast({ tone: "ok", title: `Committed ${branch}`, detail: `${result.flushed.length} intent(s) sent; new baseline ${result.new_baseline.slice(7, 15)}` });
    await refreshGraph();
    return result;
  } catch (error) {
    if (error instanceof ApiError && !error.unauthorized) {
      void refreshGraph();
      return error;
    }
    handleError(error, "Commit failed");
    return error instanceof ApiError ? error : new ApiError(0, "FV-UNKNOWN", String(error));
  }
}

export async function recover(branch: string): Promise<void> {
  try {
    const { actions } = await api().recover(branch);
    const summary = actions.length ? actions.map((a) => `${a.commit_id.slice(0, 10)} ${a.outcome}`).join(", ") : "nothing to recover";
    toast({ tone: actions.some((a) => a.outcome === "partial") ? "error" : "ok", title: `Recover ${branch}`, detail: summary });
    await refreshGraph();
  } catch (error) {
    handleError(error, "Recover failed");
  }
}
