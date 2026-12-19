import { describe, expect, it, vi } from "vitest";
import { createBackend } from "../test/backend";
import { json } from "../test/fixtures";
import { ApiError, createClient, probeHealth } from "./client";

describe("REST client", () => {
  it("sends the bearer token, encodes path segments, and never sends cookies", async () => {
    const backend = createBackend();
    const c = createClient("tok", backend.fetch);
    await c.status();
    await c.decide("ap/1", true);
    expect(backend.sent.map((s) => [s.method, s.path, s.auth])).toEqual([
      ["GET", "/api/status", "Bearer tok"],
      ["POST", "/api/approvals/ap%2F1", "Bearer tok"],
    ]);
    expect(backend.sent[1]?.body).toEqual({ approved: true, reason: "", by: "cockpit" });
    const init = vi.mocked(backend.fetch).mock.calls[0]?.[1];
    expect(init?.credentials).toBe("omit");
  });

  it("surfaces the backend's stable error code, not a traceback", async () => {
    const backend = createBackend();
    backend.override((_m, p) => (p.endsWith("/commit") ? json({ error: { code: "FV-COMMIT-DRIFT", message: "live drifted" } }, 409) : undefined));
    const err = await createClient("t", backend.fetch).commit("main", true).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err).toMatchObject({ status: 409, code: "FV-COMMIT-DRIFT", message: "live drifted", unauthorized: false });
  });

  it("maps non-JSON failures and network errors to ApiError", async () => {
    const html = vi.fn(() => Promise.resolve(new Response("<h1>bad gateway</h1>", { status: 502, statusText: "Bad Gateway" })));
    await expect(createClient("t", html).dag()).rejects.toMatchObject({ code: "FV-API-502" });
    const down = vi.fn(async () => Promise.reject(new TypeError("Failed to fetch")));
    await expect(createClient("t", down).dag()).rejects.toMatchObject({ status: 0, code: "FV-NET" });
    const unauth = vi.fn(() => Promise.resolve(json({ error: { code: "FV-AUTH", message: "bad token" } }, 401)));
    await expect(createClient("t", unauth).dag()).rejects.toMatchObject({ unauthorized: true });
  });

  it("probes health without credentials", async () => {
    const backend = createBackend();
    expect(await probeHealth(backend.fetch)).toMatchObject({ ok: true });
    expect(backend.sent[0]?.auth).toBeNull();
    expect(await probeHealth(async () => Promise.reject(new Error("x")))).toBeNull();
  });
});
