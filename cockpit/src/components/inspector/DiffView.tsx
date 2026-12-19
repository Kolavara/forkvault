import { Highlight, Prism, type PrismTheme } from "prism-react-renderer";
import { memo, useMemo } from "react";
import { parseUnifiedDiff, type DiffLine } from "../../lib/diff";

const MAX_LINES = 1500;

// Restrained syntax colors: the diff gutters carry the meaning, code stays readable.
const THEME: PrismTheme = {
  plain: { color: "#c9ceD8", backgroundColor: "transparent" },
  styles: [
    { types: ["comment", "prolog", "doctype", "cdata"], style: { color: "#737c8f" } },
    { types: ["keyword", "builtin", "boolean", "important", "atrule"], style: { color: "#9db4d8" } },
    { types: ["string", "char", "attr-value", "regex", "inserted"], style: { color: "#d4c19a" } },
    { types: ["number", "constant", "symbol"], style: { color: "#d4c19a" } },
    { types: ["function", "class-name", "tag", "selector"], style: { color: "#eef0f4" } },
    { types: ["punctuation", "operator"], style: { color: "#8a93a5" } },
    { types: ["property", "attr-name", "variable"], style: { color: "#c9ceD8" } },
  ],
};

const ROW: Record<DiffLine["kind"], string> = {
  add: "bg-commit/[0.08]",
  del: "bg-signal/[0.08]",
  ctx: "",
  hunk: "bg-elevated",
  note: "",
};

const SIGN: Record<DiffLine["kind"], string> = { add: "+", del: "−", ctx: " ", hunk: "", note: "" };

const Code = memo(function Code({ text, language }: { text: string; language: string }) {
  if (!text) return <span> </span>;
  if (!Prism.languages[language]) return <span>{text}</span>;
  return (
    <Highlight code={text} language={language} theme={THEME}>
      {({ tokens, getTokenProps }) => (
        <>
          {(tokens[0] ?? []).map((token, i) => (
            <span key={i} {...getTokenProps({ token })} />
          ))}
        </>
      )}
    </Highlight>
  );
});

export function DiffView({ patch, language }: { patch: string; language: string }) {
  const parsed = useMemo(() => parseUnifiedDiff(patch), [patch]);
  if (parsed.binary) return <p className="px-4 py-3 text-xs text-fg-2">Binary file: no text diff.</p>;
  if (parsed.lines.length === 0) return <p className="px-4 py-3 text-xs text-fg-2">No content change (mode or metadata only).</p>;
  const lines = parsed.lines.slice(0, MAX_LINES);
  return (
    <div className="overflow-x-auto font-mono text-[11.5px] leading-[18px]" role="table" aria-label="Unified diff">
      <div className="min-w-max">
        {lines.map((l, i) => (
          <div key={i} role="row" className={`grid grid-cols-[40px_40px_16px_1fr] ${ROW[l.kind]}`}>
            {l.kind === "hunk" ? (
              <span role="cell" className="col-span-4 px-3 text-fg-3">
                {l.text}
              </span>
            ) : (
              <>
                <span role="cell" className="tnum select-none pr-2 text-right text-fg-3">
                  {l.oldNo ?? ""}
                </span>
                <span role="cell" className="tnum select-none pr-2 text-right text-fg-3">
                  {l.newNo ?? ""}
                </span>
                <span role="cell" className={`select-none text-center ${l.kind === "add" ? "text-commit" : l.kind === "del" ? "text-signal" : "text-fg-3"}`}>
                  {SIGN[l.kind]}
                </span>
                <span role="cell" className="whitespace-pre pr-4">
                  {l.kind === "note" ? <span className="text-fg-3">{l.text}</span> : <Code text={l.text} language={language} />}
                </span>
              </>
            )}
          </div>
        ))}
        {parsed.lines.length > MAX_LINES && <div className="px-4 py-2 text-fg-3">{parsed.lines.length - MAX_LINES} more lines not shown</div>}
      </div>
    </div>
  );
}
