import { describe, expect, it } from "vitest";
import { diff } from "../test/fixtures";
import { languageFor, parseUnifiedDiff } from "./diff";

describe("parseUnifiedDiff", () => {
  it("numbers lines from the hunk header and counts changes", () => {
    const parsed = parseUnifiedDiff("--- a/x\n+++ b/x\n@@ -10,3 +10,4 @@ def f\n ctx\n-old\n+new\n+more\n\\ No newline at end of file");
    expect(parsed.additions).toBe(2);
    expect(parsed.deletions).toBe(1);
    expect(parsed.lines.map((l) => [l.kind, l.oldNo, l.newNo])).toEqual([
      ["hunk", null, null],
      ["ctx", 10, 10],
      ["del", 11, null],
      ["add", null, 11],
      ["add", null, 12],
      ["note", null, null],
    ]);
  });

  it("recognises binary patches", () => {
    const parsed = parseUnifiedDiff("Binary files a/logo.png and b/logo.png differ");
    expect(parsed.binary).toBe(true);
    expect(parsed.lines).toHaveLength(1);
  });

  it("parses the server's real patch for the tax rate change", () => {
    const patch = diff.patches?.["src/billing/tax.py"] ?? "";
    const parsed = parseUnifiedDiff(patch);
    expect(parsed.additions).toBe(1);
    expect(parsed.deletions).toBe(1);
    expect(parsed.lines.find((l) => l.kind === "add")?.text).toContain("0.0725");
  });
});

describe("languageFor", () => {
  it("maps extensions and falls back to plain", () => {
    expect(languageFor("src/a.py")).toBe("python");
    expect(languageFor("Config.YAML")).toBe("yaml");
    expect(languageFor("Makefile")).toBe("plain");
  });
});
