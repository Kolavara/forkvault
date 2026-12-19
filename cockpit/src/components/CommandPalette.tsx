import { Command } from "cmdk";
import { ArrowUpToLine, Box, Check, CornerDownRight, GitCompareArrows, GitFork, LifeBuoy, Maximize, Network, Search, ShieldBan, SquareTerminal, Undo2, X } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import type { ReactNode } from "react";
import { shortHash } from "../lib/format";
import { decide } from "../state/controller";
import { useGraph } from "../state/derived";
import { stage } from "../state/stage";
import { NO_BRANCHES, armCompare, clearCompare, select, setPalette, setTargetBranch, setView, toggleConsole, useCockpit } from "../state/store";
import { useBranchActions } from "../hooks/useBranchActions";
import { ICON } from "../lib/icon";
import { ActionIcon } from "./icons";

function Item({ value, keywords, onSelect, icon, children, hint }: { value: string; keywords?: string[]; onSelect: () => void; icon: ReactNode; children: ReactNode; hint?: string }) {
  return (
    <Command.Item
      value={value}
      keywords={keywords}
      onSelect={() => {
        setPalette(false);
        onSelect();
      }}
      className="flex h-8 cursor-default items-center gap-2.5 rounded-xs px-2.5 text-sm text-fg-2 data-[selected=true]:bg-hover data-[selected=true]:text-fg"
    >
      <span className="flex w-4 justify-center text-fg-3">{icon}</span>
      <span className="min-w-0 flex-1 truncate">{children}</span>
      {hint && <span className="kbd">{hint}</span>}
    </Command.Item>
  );
}

const group = "[&_[cmdk-group-heading]]:px-2.5 [&_[cmdk-group-heading]]:pb-1 [&_[cmdk-group-heading]]:pt-2.5 [&_[cmdk-group-heading]]:text-2xs [&_[cmdk-group-heading]]:text-fg-3";

export function CommandPalette() {
  const open = useCockpit((s) => s.paletteOpen);
  const branches = useCockpit((s) => s.status?.branches ?? NO_BRANCHES);
  const approvals = useCockpit((s) => s.approvals);
  const compare = useCockpit((s) => s.compare);
  const graph = useGraph();
  const a = useBranchActions();
  const go = (id: string) => {
    select(id.startsWith("attempt:") ? { kind: "attempt", id } : { kind: "node", id });
    stage().focus(id);
  };
  const checkpoints = [...(graph?.nodes ?? [])].sort((x, y) => (y.summary?.seq ?? 0) - (x.summary?.seq ?? 0));

  return (
    <AnimatePresence>
      {open && (
        <motion.div
          className="fixed inset-0 z-50 flex items-start justify-center bg-black/50 pt-[14vh]"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: 0.1 }}
          onMouseDown={(e) => e.target === e.currentTarget && setPalette(false)}
        >
          <motion.div
            initial={{ opacity: 0, y: -6, scale: 0.99 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: -4 }}
            transition={{ type: "spring", stiffness: 560, damping: 40 }}
            className="w-[600px] overflow-hidden rounded-md border border-line-strong bg-panel"
            style={{ boxShadow: "var(--shadow-float)" }}
          >
            <Command label="Command palette" loop>
              <div className="flex h-11 items-center gap-2.5 border-b border-line px-3.5">
                <Search {...ICON} className="text-fg-3" aria-hidden="true" />
                <Command.Input autoFocus placeholder="Search checkpoints by hash, file, or step; run an action" className="h-full flex-1 bg-transparent text-sm text-fg outline-none placeholder:text-fg-3" />
                <span className="kbd">esc</span>
              </div>
              <Command.List className="max-h-[420px] overflow-y-auto p-1.5">
                <Command.Empty className="px-3 py-6 text-center text-sm text-fg-3">No match.</Command.Empty>
                {approvals.length > 0 && (
                  <Command.Group heading="Pending approvals" className={group}>
                    {approvals.map((ap) => (
                      <div key={ap.approval_id}>
                        <Item value={`approve ${ap.subject} ${ap.approval_id}`} onSelect={() => void decide(ap.approval_id, true)} icon={<Check {...ICON} className="text-commit" />}>
                          Approve <span className="font-mono text-xs">{ap.subject}</span>
                        </Item>
                        <Item value={`deny ${ap.subject} ${ap.approval_id}`} onSelect={() => void decide(ap.approval_id, false)} icon={<X {...ICON} className="text-signal" />}>
                          Deny <span className="font-mono text-xs">{ap.subject}</span>
                        </Item>
                      </div>
                    ))}
                  </Command.Group>
                )}
                <Command.Group heading={`Actions on ${a.branch?.name ?? "branch"}`} className={group}>
                  {a.canCommit && (
                    <Item value="commit branch flight check" onSelect={a.commit} icon={<ArrowUpToLine {...ICON} />}>
                      Commit {a.branch?.name}…
                    </Item>
                  )}
                  {a.canFork && (
                    <Item value="fork branch" onSelect={a.fork} icon={<GitFork {...ICON} />}>
                      Fork from {a.selectedNode ? shortHash(a.selectedNode) : a.branch?.name}…
                    </Item>
                  )}
                  {a.canRollback && (
                    <Item value="rollback" onSelect={a.rollback} icon={<Undo2 {...ICON} />}>
                      Roll back {a.branch?.name} to {shortHash(a.selectedNode)}…
                    </Item>
                  )}
                  {a.branch && (
                    <Item value="recover partial commit journal" onSelect={a.recover} icon={<LifeBuoy {...ICON} />}>
                      Recover {a.branch.name}
                    </Item>
                  )}
                </Command.Group>
                <Command.Group heading="View" className={group}>
                  <Item value="2d graph view" onSelect={() => setView("2d")} icon={<Network {...ICON} />} hint="1">
                    Show 2D graph
                  </Item>
                  <Item value="3d vault view" onSelect={() => setView("3d")} icon={<Box {...ICON} />} hint="2">
                    Show 3D vault
                  </Item>
                  <Item value="fit view reset camera" onSelect={() => stage().fit()} icon={<Maximize {...ICON} />} hint="F">
                    Fit view
                  </Item>
                  <Item value="telemetry console toggle" onSelect={toggleConsole} icon={<SquareTerminal {...ICON} />} hint="`">
                    Toggle telemetry console
                  </Item>
                  <Item value="compare two checkpoints" onSelect={armCompare} icon={<GitCompareArrows {...ICON} />} hint="C">
                    Compare two checkpoints
                  </Item>
                  {compare.a && (
                    <Item value="clear compare" onSelect={clearCompare} icon={<X {...ICON} />}>
                      Clear compare
                    </Item>
                  )}
                </Command.Group>
                <Command.Group heading="Branches" className={group}>
                  {branches.map((b) => (
                    <Item
                      key={b.name}
                      value={`branch ${b.name} ${b.head}`}
                      onSelect={() => {
                        setTargetBranch(b.name);
                        go(b.head);
                      }}
                      icon={<CornerDownRight {...ICON} />}
                    >
                      <span className="font-mono">{b.name}</span> <span className="font-mono text-2xs text-fg-3">{shortHash(b.head)}</span>
                    </Item>
                  ))}
                </Command.Group>
                <Command.Group heading="Checkpoints" className={group}>
                  {checkpoints.map((g) => {
                    const s = g.summary;
                    if (g.attempt) {
                      return (
                        <Item key={g.id} value={`blocked ${g.attempt.code} ${g.attempt.action?.target ?? ""} ${g.attempt.branch} ${g.id}`} onSelect={() => go(g.id)} icon={<ShieldBan {...ICON} className="text-signal" />}>
                          <span className="text-signal">Blocked</span> <span className="font-mono text-xs">{g.attempt.code}</span>{" "}
                          <span className="font-mono text-2xs text-fg-3">{g.attempt.action?.target}</span>
                        </Item>
                      );
                    }
                    if (!s) return null;
                    return (
                      <Item key={g.id} value={`${s.node_id.slice(7)} step ${s.seq} ${s.action_kind ?? "root"} ${s.action_target ?? ""} ${g.lane}`} keywords={[shortHash(s.node_id)]} onSelect={() => go(g.id)} icon={<ActionIcon kind={s.action_kind} {...ICON} />}>
                        <span className="font-mono text-xs text-fg">{shortHash(s.node_id)}</span> <span className="tnum font-mono text-2xs text-fg-3">#{s.seq}</span>{" "}
                        <span className="font-mono text-2xs">{s.action_target ?? "root"}</span> <span className="font-mono text-2xs text-fg-3">{g.lane}</span>
                      </Item>
                    );
                  })}
                </Command.Group>
              </Command.List>
            </Command>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}
