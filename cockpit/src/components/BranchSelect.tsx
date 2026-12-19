import { ChevronDown } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import type { BranchSummary } from "../api/types";
import { shortHash } from "../lib/format";
import { laneColor } from "../lib/lanes";
import { NO_BRANCHES, setTargetBranch, useCockpit } from "../state/store";
import { ICON } from "../lib/icon";

const STATUS_COLOR: Partial<Record<BranchSummary["status"], string>> = {
  awaiting_approval: "var(--semantic-staged)",
  halted: "var(--accent-signal)",
  quarantined: "var(--accent-signal)",
  committed: "var(--semantic-commit)",
};

/** Picks the target branch for Fork / Rollback / Commit (the server's active branch is fixed). */
export function BranchSelect() {
  const branches = useCockpit((s) => s.status?.branches ?? NO_BRANCHES);
  const target = useCockpit((s) => s.targetBranch);
  const [open, setOpen] = useState(false);
  const [cursor, setCursor] = useState(0);
  const root = useRef<HTMLDivElement>(null);
  const current = branches.find((b) => b.name === target);

  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => !root.current?.contains(e.target as Node) && setOpen(false);
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);

  const choose = (name: string) => {
    setTargetBranch(name);
    setOpen(false);
  };
  const onKey = (e: KeyboardEvent) => {
    if (!open && (e.key === "ArrowDown" || e.key === "Enter" || e.key === " ")) {
      e.preventDefault();
      setCursor(Math.max(0, branches.findIndex((b) => b.name === target)));
      return setOpen(true);
    }
    if (!open) return;
    if (e.key === "ArrowDown") setCursor((c) => Math.min(c + 1, branches.length - 1));
    else if (e.key === "ArrowUp") setCursor((c) => Math.max(c - 1, 0));
    else if (e.key === "Enter") {
      const b = branches[cursor];
      if (b) choose(b.name);
    } else if (e.key === "Escape" || e.key === "Tab") return setOpen(false);
    else return;
    e.preventDefault();
    e.stopPropagation();
  };

  return (
    <div ref={root} className="relative" onKeyDown={onKey}>
      <button
        type="button"
        className="ctl w-[184px] justify-between"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={`Target branch: ${target ?? "none"}`}
        onClick={() => setOpen((o) => !o)}
      >
        <span className="flex min-w-0 items-center gap-2">
          <span className="h-2 w-[3px] shrink-0" style={{ background: laneColor(target ?? "main") }} aria-hidden="true" />
          <span className="truncate font-mono">{target ?? "—"}</span>
        </span>
        <span className="flex items-center gap-1.5">
          {current && current.alerts.critical > 0 && <span className="tnum font-mono text-2xs text-signal">{current.alerts.critical}</span>}
          <ChevronDown {...ICON} className="text-fg-3" />
        </span>
      </button>
      <AnimatePresence>
        {open && (
          <motion.ul
            role="listbox"
            aria-label="Branches"
            aria-activedescendant={`branch-opt-${cursor}`}
            className="absolute left-0 top-[34px] z-40 w-[300px] rounded-sm border border-line-strong bg-elevated py-1"
            style={{ boxShadow: "var(--shadow-float)" }}
            initial={{ opacity: 0, y: -4 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -4 }}
            transition={{ duration: 0.12 }}
          >
            {branches.map((b, i) => (
              <li
                key={b.name}
                id={`branch-opt-${i}`}
                role="option"
                aria-selected={b.name === target}
                className={`grid cursor-default grid-cols-[3px_1fr_auto] items-center gap-x-2.5 px-3 py-1.5 ${i === cursor ? "bg-hover" : ""}`}
                onMouseEnter={() => setCursor(i)}
                onClick={() => choose(b.name)}
              >
                <span className="h-6 w-[3px]" style={{ background: laneColor(b.name) }} aria-hidden="true" />
                <span className="min-w-0">
                  <span className="block truncate font-mono text-sm text-fg">{b.name}</span>
                  <span className="tnum block font-mono text-2xs text-fg-3">
                    head {shortHash(b.head)} · gen {b.generation}
                  </span>
                </span>
                <span className="flex flex-col items-end gap-0.5 text-2xs">
                  <span style={{ color: STATUS_COLOR[b.status] ?? "var(--text-secondary)" }}>{b.status.replace("_", " ")}</span>
                  {(b.alerts.critical > 0 || b.alerts.warn > 0) && (
                    <span className="tnum font-mono">
                      {b.alerts.critical > 0 && <span className="text-signal">{b.alerts.critical} critical </span>}
                      {b.alerts.warn > 0 && <span className="text-staged">{b.alerts.warn} warn</span>}
                    </span>
                  )}
                </span>
              </li>
            ))}
          </motion.ul>
        )}
      </AnimatePresence>
    </div>
  );
}
