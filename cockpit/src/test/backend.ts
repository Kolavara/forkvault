// An in-memory stand-in for `forkvault serve`: REST routed to captured fixtures, plus a scriptable
// WebSocket. Every request is recorded so tests can assert exactly what the UI sent.
import { vi } from "vitest";
import type { DiffResponse, NodeDetail } from "../api/types";
import { approvals, dag, diff, json, nodes, status } from "./fixtures";

export interface Sent {
  method: string;
  path: string;
  auth: string | null;
  body: unknown;
}

export interface Backend {
  fetch: typeof fetch;
  sent: Sent[];
  /** Override one route: return a Response (or undefined to fall through to the fixtures). */
  override: (fn: (method: string, path: string) => Response | undefined) => void;
}

const byId = new Map<string, NodeDetail>(Object.values(nodes).map((n) => [n.summary.node_id, n]));

function fixtureRoute(method: string, url: URL): Response {
  const path = url.pathname;
  if (path === "/api/health") return json({ ok: true, version: "0.4.0" });
  if (path === "/api/status") return json(status);
  if (path === "/api/dag") return json(dag);
  if (path === "/api/approvals") return json({ approvals });
  if (path.startsWith("/api/nodes/")) {
    const id = decodeURIComponent(path.slice("/api/nodes/".length));
    const known = byId.get(id);
    if (known) return json(known);
    const summary = dag.nodes.find((n) => n.node_id === id);
    if (!summary) return json({ error: { code: "FV-NOT-FOUND", message: "no such node" } }, 404);
    return json({ summary, node: {}, decisions: [], files: [], db: [], intents: [] });
  }
  if (path === "/api/diff") return json({ comparison: { ...diff.comparison, from_id: url.searchParams.get("from_id") ?? "", to_id: url.searchParams.get("to_id") ?? "" }, patches: url.searchParams.get("patch") === "true" ? diff.patches : {} } satisfies DiffResponse);
  if (method === "POST" && path.startsWith("/api/approvals/")) return json({ approval_id: path.split("/").pop(), approved: true });
  return json({ error: { code: "FV-API-404", message: `no route ${method} ${path}` } }, 404);
}

export function createBackend(): Backend {
  const sent: Sent[] = [];
  let override: (method: string, path: string) => Response | undefined = () => undefined;
  const fetchImpl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(input instanceof Request ? input.url : input, "http://127.0.0.1:8765");
    const method = init?.method ?? "GET";
    const headers = new Headers(init?.headers);
    sent.push({ method, path: url.pathname + url.search, auth: headers.get("Authorization"), body: typeof init?.body === "string" ? (JSON.parse(init.body) as unknown) : undefined });
    await Promise.resolve();
    return override(method, url.pathname) ?? fixtureRoute(method, url);
  });
  return { fetch: fetchImpl, sent, override: (fn) => (override = fn) };
}

/** Minimal WebSocket double: tests drive open/message/close explicitly. */
export class FakeSocket {
  static instances: FakeSocket[] = [];
  readyState = 0;
  onopen: (() => void) | null = null;
  onmessage: ((m: MessageEvent) => void) | null = null;
  onclose: ((c: CloseEvent) => void) | null = null;
  closedWith: number | null = null;

  constructor(readonly url: string) {
    FakeSocket.instances.push(this);
  }

  open(): void {
    this.readyState = 1;
    this.onopen?.();
  }

  emit(data: unknown): void {
    this.onmessage?.({ data: typeof data === "string" ? data : JSON.stringify(data) } as MessageEvent);
  }

  serverClose(code: number): void {
    this.readyState = 3;
    this.onclose?.({ code } as CloseEvent);
  }

  close(code = 1000): void {
    this.closedWith = code;
    this.readyState = 3;
  }

  static latest(): FakeSocket {
    const s = FakeSocket.instances.at(-1);
    if (!s) throw new Error("no socket opened");
    return s;
  }
}

export function socketFactory(url: string): WebSocket {
  return new FakeSocket(url) as unknown as WebSocket;
}
