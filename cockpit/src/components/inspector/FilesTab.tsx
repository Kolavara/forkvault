import { useState } from "react";
import type { FileDelta } from "../../api/types";
import { languageFor, parseUnifiedDiff } from "../../lib/diff";
import { fmtBytes } from "../../lib/format";
import { DiffView } from "./DiffView";
import { Empty } from "./Empty";

const OP: Record<FileDelta["op"], { glyph: string; color: string; label: string }> = {
  add: { glyph: "A", color: "var(--semantic-commit)", label: "added" },
  modify: { glyph: "M", color: "var(--text-secondary)", label: "modified" },
  delete: { glyph: "D", color: "var(--accent-signal)", label: "deleted" },
  mode: { glyph: "P", color: "var(--text-secondary)", label: "mode changed" },
};

export function FilesTab({ files, patches }: { files: readonly FileDelta[]; patches: Record<string, string> }) {
  const [picked, setPicked] = useState<string | null>(null);
  if (files.length === 0) return <Empty title="No file changes" body="This step did not touch the workspace files." />;
  const active = files.find((f) => f.path === picked) ?? files[0]!;
  const counts = new Map(files.map((f) => [f.path, patches[f.path] ? parseUnifiedDiff(patches[f.path]!) : null]));
  const totals = [...counts.values()].reduce((acc, p) => ({ add: acc.add + (p?.additions ?? 0), del: acc.del + (p?.deletions ?? 0) }), { add: 0, del: 0 });
  const patch = patches[active.path];

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex items-center justify-between px-4 pb-1.5 pt-3">
        <span className="label">
          {files.length} file{files.length === 1 ? "" : "s"}
        </span>
        <span className="tnum font-mono text-2xs">
          <span className="text-commit">+{totals.add}</span> <span className="text-signal">−{totals.del}</span>
        </span>
      </div>
      <ul className="max-h-[132px] shrink-0 overflow-y-auto border-b border-line px-2 pb-2" role="listbox" aria-label="Changed files">
        {files.map((f) => {
          const op = OP[f.op];
          const c = counts.get(f.path);
          const slash = f.path.lastIndexOf("/");
          const isActive = f.path === active.path;
          return (
            <li key={f.path} role="option" aria-selected={isActive}>
              <button
                type="button"
                className={`grid w-full grid-cols-[14px_1fr_auto] items-center gap-2 rounded-xs px-2 py-1 text-left ${isActive ? "bg-elevated" : "hover:bg-hover"}`}
                onClick={() => setPicked(f.path)}
                title={`${f.path} (${op.label})`}
              >
                <span className="font-mono text-2xs font-semibold" style={{ color: op.color }}>
                  {op.glyph}
                </span>
                <span className="truncate font-mono text-xs">
                  <span className="text-fg-3">{slash >= 0 ? f.path.slice(0, slash + 1) : ""}</span>
                  <span className="text-fg">{f.path.slice(slash + 1)}</span>
                </span>
                <span className="tnum font-mono text-2xs">
                  {f.binary ? (
                    <span className="text-fg-3">bin {fmtBytes(f.size_after)}</span>
                  ) : c ? (
                    <>
                      <span className="text-commit">+{c.additions}</span> <span className="text-signal">−{c.deletions}</span>
                    </>
                  ) : null}
                </span>
              </button>
            </li>
          );
        })}
      </ul>
      <div className="min-h-0 flex-1 overflow-auto py-1">
        {patch !== undefined ? (
          <DiffView patch={patch} language={languageFor(active.path)} />
        ) : (
          <p className="px-4 py-3 text-xs text-fg-2">{active.kind === "symlink" ? "Symlink change: no text diff." : "No patch available for this file."}</p>
        )}
      </div>
    </div>
  );
}
