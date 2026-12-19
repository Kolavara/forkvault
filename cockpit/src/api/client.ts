// REST client for the Cockpit API. Same-origin in dev (Vite proxy) and in production.
import type {
  ApprovalDecisionResponse,
  Branch,
  CommitResponse,
  DagView,
  DiffResponse,
  ErrorResponse,
  Health,
  NodeDetail,
  PendingApproval,
  RecoverResponse,
  StatusResponse,
} from "./types";

/** A structured API failure: the backend's stable `FV-…` code, never a traceback. */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }

  get unauthorized(): boolean {
    return this.status === 401;
  }
}

function isErrorResponse(value: unknown): value is ErrorResponse {
  if (typeof value !== "object" || value === null || !("error" in value)) return false;
  const error = value.error;
  return typeof error === "object" && error !== null && "code" in error && "message" in error;
}

export interface ApiClient {
  health(): Promise<Health>;
  status(): Promise<StatusResponse>;
  dag(): Promise<DagView>;
  node(id: string): Promise<NodeDetail>;
  diff(fromId: string, toId: string, patch?: boolean): Promise<DiffResponse>;
  approvals(): Promise<PendingApproval[]>;
  decide(id: string, approved: boolean, reason?: string): Promise<ApprovalDecisionResponse>;
  fork(name: string, fromRef: string): Promise<Branch>;
  rollback(branch: string, target: string): Promise<Branch>;
  commit(branch: string, approved: boolean): Promise<CommitResponse>;
  recover(branch: string): Promise<RecoverResponse>;
}

export function createClient(token: string, fetchImpl: typeof fetch = fetch.bind(globalThis)): ApiClient {
  async function request<T>(method: "GET" | "POST", path: string, body?: unknown): Promise<T> {
    const headers: Record<string, string> = { Authorization: `Bearer ${token}`, Accept: "application/json" };
    if (body !== undefined) headers["Content-Type"] = "application/json";
    let response: Response;
    try {
      response = await fetchImpl(path, {
        method,
        headers,
        body: body === undefined ? null : JSON.stringify(body),
        credentials: "omit",
        cache: "no-store",
      });
    } catch {
      throw new ApiError(0, "FV-NET", "the ForkVault server is not reachable");
    }
    const payload: unknown = await response.json().catch(() => null);
    if (!response.ok) {
      if (isErrorResponse(payload)) throw new ApiError(response.status, payload.error.code, payload.error.message);
      throw new ApiError(response.status, `FV-API-${response.status}`, response.statusText || "request failed");
    }
    return payload as T;
  }

  const seg = encodeURIComponent;
  return {
    health: () => request("GET", "/api/health"),
    status: () => request("GET", "/api/status"),
    dag: () => request("GET", "/api/dag"),
    node: (id) => request("GET", `/api/nodes/${seg(id)}`),
    diff: (fromId, toId, patch = true) =>
      request("GET", `/api/diff?${new URLSearchParams({ from_id: fromId, to_id: toId, patch: String(patch) }).toString()}`),
    approvals: async () => (await request<{ approvals: PendingApproval[] }>("GET", "/api/approvals")).approvals,
    decide: (id, approved, reason = "") => request("POST", `/api/approvals/${seg(id)}`, { approved, reason, by: "cockpit" }),
    fork: (name, fromRef) => request("POST", "/api/branches/fork", { name, from_ref: fromRef }),
    rollback: (branch, target) => request("POST", `/api/branches/${seg(branch)}/rollback`, { target }),
    commit: (branch, approved) => request("POST", `/api/branches/${seg(branch)}/commit`, { approved }),
    recover: (branch) => request("POST", `/api/branches/${seg(branch)}/recover`),
  };
}

/** Unauthenticated liveness probe used by the token gate. */
export async function probeHealth(fetchImpl: typeof fetch = fetch.bind(globalThis)): Promise<Health | null> {
  try {
    const response = await fetchImpl("/api/health", { cache: "no-store", credentials: "omit" });
    return response.ok ? ((await response.json()) as Health) : null;
  } catch {
    return null;
  }
}
