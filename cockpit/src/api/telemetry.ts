// WS /ws/telemetry client: history then live frames, reconnect with backoff, dedupe by event_id.
// Close codes: 4401 bad token (stop, re-authenticate), 4403 bad origin (stop).
import type { FvEvent } from "./types";

export type LinkState = "connecting" | "live" | "retrying" | "unauthorized" | "forbidden";

export interface TelemetryHandlers {
  onEvents(events: FvEvent[]): void;
  onState(state: LinkState): void;
}

export interface TelemetryOptions {
  url?: string;
  socketFactory?: (url: string) => WebSocket;
  /** Frames are delivered in batches at most this often (keeps React renders bounded). */
  flushMs?: number;
}

const BACKOFF_MS = [500, 1000, 2000, 4000, 8000];

export function telemetryUrl(token: string, loc: Location = window.location): string {
  const scheme = loc.protocol === "https:" ? "wss:" : "ws:";
  return `${scheme}//${loc.host}/ws/telemetry?token=${encodeURIComponent(token)}`;
}

function isEvent(value: unknown): value is FvEvent {
  if (typeof value !== "object" || value === null) return false;
  const v = value as Record<string, unknown>;
  return typeof v.event_id === "string" && typeof v.type === "string" && typeof v.seq === "number";
}

export class TelemetryLink {
  private socket: WebSocket | null = null;
  private attempt = 0;
  private stopped = false;
  private retryTimer: ReturnType<typeof setTimeout> | null = null;
  private flushTimer: ReturnType<typeof setTimeout> | null = null;
  private pending: FvEvent[] = [];
  private readonly seen = new Set<string>();
  private readonly url: string;
  private readonly factory: (url: string) => WebSocket;
  private readonly flushMs: number;

  constructor(
    token: string,
    private readonly handlers: TelemetryHandlers,
    options: TelemetryOptions = {},
  ) {
    this.url = options.url ?? telemetryUrl(token);
    this.factory = options.socketFactory ?? ((u) => new WebSocket(u));
    this.flushMs = options.flushMs ?? 60;
  }

  start(): void {
    this.stopped = false;
    this.open();
  }

  stop(): void {
    this.stopped = true;
    if (this.retryTimer) clearTimeout(this.retryTimer);
    if (this.flushTimer) clearTimeout(this.flushTimer);
    this.retryTimer = this.flushTimer = null;
    const socket = this.socket;
    this.socket = null;
    if (socket && socket.readyState <= 1) socket.close(1000);
  }

  private open(): void {
    this.handlers.onState(this.attempt === 0 ? "connecting" : "retrying");
    const socket = this.factory(this.url);
    this.socket = socket;
    socket.onopen = () => {
      this.attempt = 0;
      this.handlers.onState("live");
    };
    socket.onmessage = (message: MessageEvent) => this.receive(message.data);
    socket.onclose = (close: CloseEvent) => {
      if (this.socket !== socket || this.stopped) return;
      this.socket = null;
      if (close.code === 4401) return this.handlers.onState("unauthorized");
      if (close.code === 4403) return this.handlers.onState("forbidden");
      this.handlers.onState("retrying");
      const delay = BACKOFF_MS[Math.min(this.attempt, BACKOFF_MS.length - 1)] ?? 8000;
      this.attempt += 1;
      this.retryTimer = setTimeout(() => this.open(), delay);
    };
  }

  private receive(raw: unknown): void {
    if (typeof raw !== "string") return;
    let parsed: unknown;
    try {
      parsed = JSON.parse(raw);
    } catch {
      return; // not an event frame: ignore (consumers ignore what they do not understand)
    }
    if (!isEvent(parsed) || this.seen.has(parsed.event_id)) return;
    this.seen.add(parsed.event_id);
    this.pending.push(parsed);
    this.flushTimer ??= setTimeout(() => this.flush(), this.flushMs);
  }

  private flush(): void {
    this.flushTimer = null;
    if (this.pending.length === 0) return;
    const batch = this.pending;
    this.pending = [];
    this.handlers.onEvents(batch);
  }
}
