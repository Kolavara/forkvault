import { ArrowUpToLine, Bell, GitFork, LifeBuoy, Undo2 } from "lucide-react";
import { useBranchActions } from "../hooks/useBranchActions";
import { MOD } from "../lib/platform";
import { setPalette, useCockpit } from "../state/store";
import { BranchSelect } from "./BranchSelect";
import { BudgetMeters } from "./BudgetMeters";
import { ICON } from "../lib/icon";
import { LinkIndicator } from "./LinkIndicator";
import { Mark } from "./Mark";

export function TopBar() {
  const project = useCockpit((s) => s.status?.project);
  const pending = useCockpit((s) => s.approvals.length);
  const a = useBranchActions();
  const rollbackHint = a.canRollback
    ? `Move ${a.branch?.name} back to the selected checkpoint`
    : `Select an earlier checkpoint on ${a.branch?.name ?? "the target branch"} to roll back to it`;

  return (
    <header className="relative z-20 flex h-[52px] shrink-0 items-center gap-3.5 border-b border-line bg-panel/90 pl-3 pr-2 backdrop-blur-md">
      <span className="pointer-events-none absolute inset-x-0 bottom-[-1px] h-px" style={{ background: "linear-gradient(90deg, transparent, color-mix(in srgb, var(--brand-b) 45%, transparent) 30%, color-mix(in srgb, var(--brand-a) 35%, transparent) 70%, transparent)" }} aria-hidden="true" />
      <div className="flex shrink-0 items-center gap-2.5">
        <Mark size={22} />
        <span className="text-brand text-[14px] font-semibold tracking-[-0.015em]">ForkVault</span>
        {project && (
          <span className="hidden max-w-[160px] truncate border-l border-line pl-2.5 font-mono text-xs text-fg-2 min-[1440px]:inline" title={`project ${project}`}>
            {project}
          </span>
        )}
      </div>
      <BranchSelect />
      <div className="flex min-w-0 flex-1 justify-center">
        <BudgetMeters />
      </div>
      <div className="flex shrink-0 items-center gap-1.5">
        <div className="mr-1">
          <LinkIndicator />
        </div>
        <button type="button" className="ctl px-1.5" onClick={() => setPalette(true)} aria-label="Open command palette" title={`Command palette (${MOD}+K)`}>
          <span className="kbd border-transparent text-fg-2">{MOD} K</span>
        </button>
        <button
          type="button"
          className={`ctl px-2 ${pending ? "border-staged/60 text-staged" : "text-fg-3"}`}
          onClick={() => useCockpit.setState((s) => ({ approvalsOpen: !s.approvalsOpen }))}
          aria-label={`${pending} pending approval${pending === 1 ? "" : "s"}`}
          title="Pending approvals"
        >
          <Bell {...ICON} />
          <span className="tnum font-mono text-xs">{pending}</span>
        </button>
        <span className="mx-0.5 h-5 w-px bg-line" aria-hidden="true" />
        <button type="button" className="ctl" onClick={a.fork} disabled={!a.canFork} title="Fork a branch from the selected checkpoint">
          <GitFork {...ICON} />
          Fork
        </button>
        <button type="button" className="ctl" onClick={a.rollback} disabled={!a.canRollback} title={rollbackHint}>
          <Undo2 {...ICON} />
          Rollback
        </button>
        {a.needsRecover && (
          <button type="button" className="ctl ctl-danger" onClick={a.recover} title="The last commit is partial: resolve its journal">
            <LifeBuoy {...ICON} />
            Recover
          </button>
        )}
        <button type="button" className="ctl ctl-primary" onClick={a.commit} disabled={!a.canCommit} title={a.canCommit ? `Review and commit ${a.branch?.name}` : "Nothing to commit on this branch"}>
          <ArrowUpToLine {...ICON} />
          Commit
        </button>
      </div>
    </header>
  );
}
