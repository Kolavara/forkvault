// Unified diff parser for the per-file patches of GET /api/diff?patch=true.

export interface DiffLine {
  kind: "add" | "del" | "ctx" | "hunk" | "note";
  text: string;
  oldNo: number | null;
  newNo: number | null;
}

export interface ParsedDiff {
  lines: DiffLine[];
  additions: number;
  deletions: number;
  binary: boolean;
}

const HUNK = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)$/;

export function parseUnifiedDiff(patch: string): ParsedDiff {
  const out: DiffLine[] = [];
  let additions = 0;
  let deletions = 0;
  let oldNo = 0;
  let newNo = 0;
  const binary = /^Binary files /m.test(patch);
  for (const raw of patch.split("\n")) {
    if (raw.startsWith("--- ") || raw.startsWith("+++ ")) continue;
    const hunk = HUNK.exec(raw);
    if (hunk) {
      oldNo = Number(hunk[1]);
      newNo = Number(hunk[2]);
      out.push({ kind: "hunk", text: raw, oldNo: null, newNo: null });
    } else if (raw.startsWith("+")) {
      out.push({ kind: "add", text: raw.slice(1), oldNo: null, newNo: newNo++ });
      additions += 1;
    } else if (raw.startsWith("-")) {
      out.push({ kind: "del", text: raw.slice(1), oldNo: oldNo++, newNo: null });
      deletions += 1;
    } else if (raw.startsWith(" ")) {
      out.push({ kind: "ctx", text: raw.slice(1), oldNo: oldNo++, newNo: newNo++ });
    } else if (raw.startsWith("\\")) {
      out.push({ kind: "note", text: raw.slice(2), oldNo: null, newNo: null });
    } else if (raw.startsWith("Binary files ")) {
      out.push({ kind: "note", text: raw, oldNo: null, newNo: null });
    }
  }
  return { lines: out, additions, deletions, binary };
}

const LANGS: Record<string, string> = {
  py: "python", js: "javascript", mjs: "javascript", cjs: "javascript", jsx: "jsx", ts: "typescript",
  tsx: "tsx", json: "json", yml: "yaml", yaml: "yaml", md: "markdown", go: "go", rs: "rust",
  cpp: "cpp", cc: "cpp", c: "cpp", h: "cpp", hpp: "cpp", kt: "kotlin", swift: "swift", sql: "sql",
  html: "markup", xml: "markup", svg: "markup", css: "css", graphql: "graphql", toml: "toml", sh: "bash",
};

export function languageFor(path: string): string {
  const ext = path.split(".").pop()?.toLowerCase() ?? "";
  return LANGS[ext] ?? "plain";
}
