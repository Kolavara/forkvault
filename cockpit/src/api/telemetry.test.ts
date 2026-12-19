import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeSocket, socketFactory } from "../test/backend";
import { events } from "../test/fixtures";
import { TelemetryLink, telemetryUrl, type LinkState } from "./telemetry";
import type { FvEvent } from "./types";

function setup() {
  const batches: FvEvent[][] = [];
  const states: LinkState[] = [];
  const link = new TelemetryLink("t k", { onEvents: (b) => batches.push(b), onState: (s) => states.push(s) }, { url: "ws://x/ws/telemetry", socketFactory, flushMs: 50 });
  link.start();
  return { link, batches, states };
}

describe("TelemetryLink", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    FakeSocket.instances = [];
  });
  afterEach(() => vi.useRealTimers());

  it("builds a same-origin URL with the token encoded", () => {
    expect(telemetryUrl("a b", { protocol: "http:", host: "127.0.0.1:8765" } as Location)).toBe("ws://127.0.0.1:8765/ws/telemetry?token=a%20b");
    expect(telemetryUrl("a", { protocol: "https:", host: "h" } as Location)).toMatch(/^wss:/);
  });

  it("batches frames, drops duplicates and garbage, then dedupes the backlog after a reconnect", () => {
    const { batches, states } = setup();
    const s1 = FakeSocket.latest();
    s1.open();
    for (const e of events.slice(0, 10)) s1.emit(e);
    s1.emit(events[3]);
    s1.emit("not json");
    s1.emit({ hello: "world" });
    vi.advanceTimersByTime(50);
    expect(batches).toHaveLength(1);
    expect(batches[0]?.map((e) => e.seq)).toEqual(events.slice(0, 10).map((e) => e.seq));

    s1.serverClose(1006);
    expect(states.at(-1)).toBe("retrying");
    vi.advanceTimersByTime(500);
    const s2 = FakeSocket.latest();
    expect(s2).not.toBe(s1);
    s2.open();
    for (const e of events.slice(0, 15)) s2.emit(e); // the server replays history first
    vi.advanceTimersByTime(50);
    expect(batches[1]?.map((e) => e.seq)).toEqual(events.slice(10, 15).map((e) => e.seq));
    expect(states).toEqual(["connecting", "live", "retrying", "retrying", "live"]);
  });

  it("backs off exponentially while the server is down", () => {
    setup();
    const delays: number[] = [];
    for (let i = 0; i < 6; i += 1) {
      const before = FakeSocket.instances.length;
      FakeSocket.latest().serverClose(1006);
      let waited = 0;
      while (FakeSocket.instances.length === before) {
        vi.advanceTimersByTime(100);
        waited += 100;
      }
      delays.push(waited);
    }
    expect(delays).toEqual([500, 1000, 2000, 4000, 8000, 8000]);
  });

  it.each([
    [4401, "unauthorized"],
    [4403, "forbidden"],
  ] as const)("stops for good on close code %i", (code, state) => {
    const { states } = setup();
    FakeSocket.latest().serverClose(code);
    vi.advanceTimersByTime(20_000);
    expect(states.at(-1)).toBe(state);
    expect(FakeSocket.instances).toHaveLength(1);
  });

  it("closes cleanly on stop and ignores late callbacks", () => {
    const { link, states } = setup();
    const s = FakeSocket.latest();
    s.open();
    link.stop();
    expect(s.closedWith).toBe(1000);
    s.serverClose(1000);
    vi.advanceTimersByTime(10_000);
    expect(states).toEqual(["connecting", "live"]);
  });
});
