import { describe, expect, it } from "vitest";
import { events } from "../test/fixtures";
import { categoryOf, summarize } from "./events";
import { fmtDuration, fmtUsd, shortHash, splitUrl } from "./format";

describe("event summaries", () => {
  it("summarises every real event type without throwing", () => {
    for (const e of events) expect(typeof summarize(e)).toBe("string");
    const denied = events.find((e) => e.type === "step.denied")!;
    expect(categoryOf(denied.type)).toBe("policy");
    expect(categoryOf("secret.detected")).toBe("shield");
    expect(categoryOf("http.intent.staged")).toBe("http");
    expect(categoryOf("checkpoint.created")).toBe("step");
  });

  it("tolerates a payload that does not match its type", () => {
    const bad = { ...events[0]!, type: "commit.partial", data: {} };
    expect(summarize(bad)).toBe("");
  });

  it("never prints a secret value: findings are fingerprints only (I-10)", () => {
    const text = events.map((e) => JSON.stringify(e) + summarize(e)).join("\n");
    expect(text).not.toMatch(/prodtok-DEMO|bk-DEMO/);
    expect(text).toMatch(/fp:/);
  });
});

describe("format", () => {
  it("formats hashes, money, durations and URLs", () => {
    expect(shortHash("sha256:0123456789abcdef")).toBe("01234567");
    expect(fmtUsd("0.111750")).toMatch(/^\$0\.11/);
    expect(fmtDuration(65_000)).toBe("1m 05s");
    expect(fmtDuration(250)).toBe("250ms");
    expect(splitUrl("http://127.0.0.1:9/v1/x?a=1")).toEqual({ origin: "127.0.0.1:9", path: "/v1/x?a=1" });
    expect(splitUrl("not a url").origin).toBe("");
  });
});
