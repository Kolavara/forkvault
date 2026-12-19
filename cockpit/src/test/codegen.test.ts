// CI drift gate (Phase 4): the committed TS types must equal what the backend contracts generate.
import { execFileSync } from "node:child_process";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

describe("generated API types", () => {
  it("match docs/openapi.json and docs/events.schema.json", () => {
    const script = resolve(process.cwd(), "scripts/codegen.mjs"); // vitest runs from cockpit/
    expect(() => execFileSync(process.execPath, [script, "--check"], { stdio: "pipe" })).not.toThrow();
  }, 30_000);
});
