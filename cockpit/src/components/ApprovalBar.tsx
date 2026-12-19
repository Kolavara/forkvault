import { Check, Hourglass, X } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import { useEffect, useState } from "react";
import type { PendingApproval } from "../api/types";
import { fmtDuration } from "../lib/format";
import { decide } from "../state/controller";
import { useCockpit } from "../state/store";
import { ICON } from "../lib/icon";

function useNow(intervalMs: number): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), intervalMs);
    return () => clearInterval(t);
  }, [intervalMs]);
  return now;
}

function Row({ a, now }: { a: PendingApproval; now: number }) {
  const [busy, setBusy] = useState(false);
  const waited = now - new Date(a.requested_at).getTime();
  const act = async (approved: boolean) => {
    setBusy(true);
    await decide(a.approval_id, approved);
    setBusy(false);
  };
  return (
    <li className="grid grid-cols-[auto_1fr_auto] items-center gap-3 px-3 py-2">
      <Hourglass {...ICON} className="text-staged" aria-hidden="true" />
      <div className="min-w-0">
        <div className="flex items-baseline gap-2">
          <span className="text-sm font-medium text-fg">Approval needed</span>
          <span className="font-mono text-2xs text-fg-3">
            {a.surface} · {a.branch} · step {a.step_seq}
          </span>
          <span className="tnum ml-auto font-mono text-2xs text-staged" title={`requested ${a.requested_at}`}>
            waiting {Number.isFinite(waited) ? fmtDuration(waited) : "—"}
          </span>
        </div>
        <div className="truncate font-mono text-xs text-fg-2" title={a.subject}>
          {a.subject}
        </div>
        <div className="truncate text-2xs text-fg-3" title={a.reason}>
          {a.rule_id} · {a.reason}
        </div>
      </div>
      <div className="flex gap-1.5">
        <button type="button" className="ctl ctl-danger" disabled={busy} onClick={() => void act(false)}>
          <X {...ICON} />
          Deny
        </button>
        <button type="button" className="ctl ctl-primary" disabled={busy} onClick={() => void act(true)}>
          <Check {...ICON} />
          Approve
        </button>
      </div>
    </li>
  );
}

/** Non-blocking: opens above the canvas (in flow, never covering checkpoints); the graph stays live. */
export function ApprovalBar() {
  const approvals = useCockpit((s) => s.approvals);
  const open = useCockpit((s) => s.approvalsOpen);
  const now = useNow(1000);
  const shown = approvals.slice(0, 3);
  return (
    <AnimatePresence>
      {open && approvals.length > 0 && (
        <motion.div
          className="shrink-0 overflow-hidden"
          initial={{ opacity: 0, height: 0 }}
          animate={{ opacity: 1, height: "auto" }}
          exit={{ opacity: 0, height: 0 }}
          transition={{ type: "spring", stiffness: 520, damping: 40 }}
          role="region"
          aria-label="Pending approvals"
          aria-live="polite"
        >
          <ul className="mx-3 mt-2 divide-y divide-line rounded-sm border border-staged/50 border-l-2 border-l-staged bg-panel">
            {shown.map((a) => (
              <Row key={a.approval_id} a={a} now={now} />
            ))}
          </ul>
          {approvals.length > shown.length && <div className="mx-3 mt-1 text-right text-2xs text-fg-3">+{approvals.length - shown.length} more waiting</div>}
        </motion.div>
      )}
    </AnimatePresence>
  );
}
