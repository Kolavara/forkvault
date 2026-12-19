import { ChevronsLeft, ChevronsRight, GitCommitVertical, KeyRound, Send, ShieldAlert, ShieldBan, ShieldCheck, ShieldEllipsis } from "lucide-react";
import { useMemo, useState } from "react";
import { POSTURE_DETAIL, POSTURE_LABEL, safetySummary, type Posture } from "../../lib/safety";
import { useStepIndex } from "../../state/derived";
import { useCockpit } from "../../state/store";

const POSTURE_COLOR: Record<Posture, string> = {
  sealed: "var(--semantic-commit)",
  committed: "var(--semantic-commit)",
  attention: "var(--semantic-staged)",
  breach: "var(--accent-signal)",
};

const POSTURE_ICON: Record<Posture, typeof ShieldCheck> = {
  sealed: ShieldCheck,
  committed: ShieldCheck,
  attention: ShieldEllipsis,
  breach: ShieldAlert,
};

const KEY = "forkvault.hud";

interface StatProps {
  Icon: typeof ShieldBan;
  label: string;
  value: number;
  color: string;
  hint: string;
}

function Stat({ Icon, label, value, color, hint }: StatProps) {
  const lit = value > 0;
  return (
    <li className="flex min-w-[76px] flex-col gap-0.5 rounded-sm px-2 py-1.5" title={hint} style={{ background: lit ? `color-mix(in srgb, ${color} 8%, transparent)` : undefined }}>
      <span className="flex items-center gap-1 text-2xs text-fg-3">
        <Icon size={11} strokeWidth={1.75} style={{ color: lit ? color : undefined }} aria-hidden="true" />
        {label}
      </span>
      <span key={value} className={`tnum font-mono text-[17px] font-semibold leading-5 ${lit ? "fv-pop" : ""}`} style={{ color: lit ? color : "var(--text-muted)", textShadow: lit ? `0 0 14px ${color}` : undefined }}>
        {value}
      </span>
    </li>
  );
}

/** Floating glass HUD over the stage: the vault's safety posture and what it has held back. */
export function SafetyHud() {
  const dag = useCockpit((s) => s.dag);
  const events = useCockpit((s) => s.events);
  const pending = useCockpit((s) => s.approvals.length);
  const index = useStepIndex();
  const [open, setOpen] = useState(() => localStorage.getItem(KEY) !== "closed");
  const sum = useMemo(() => safetySummary(dag, events, index, pending), [dag, events, index, pending]);
  const color = POSTURE_COLOR[sum.posture];
  const Icon = POSTURE_ICON[sum.posture];
  const toggle = () => {
    localStorage.setItem(KEY, open ? "closed" : "open");
    setOpen(!open);
  };

  return (
    <section aria-label="Safety posture" className="glass pointer-events-auto absolute left-3 top-3 z-10 flex items-stretch overflow-hidden rounded-md">
      <div className="relative flex items-center gap-2.5 py-2 pl-3 pr-3.5" title={POSTURE_DETAIL[sum.posture]}>
        <span className="relative flex h-8 w-8 items-center justify-center rounded-full" style={{ background: `color-mix(in srgb, ${color} 14%, transparent)`, boxShadow: `0 0 0 1px color-mix(in srgb, ${color} 40%, transparent), 0 0 22px -4px ${color}` }}>
          <span className="fv-breathe absolute inset-0 rounded-full" style={{ boxShadow: `0 0 0 3px color-mix(in srgb, ${color} 18%, transparent)` }} aria-hidden="true" />
          <Icon size={16} strokeWidth={1.75} style={{ color }} aria-hidden="true" />
        </span>
        <span className="flex flex-col leading-4">
          <span className="text-2xs text-fg-3">Vault posture</span>
          <span className="text-sm font-semibold" style={{ color }}>
            {POSTURE_LABEL[sum.posture]}
          </span>
        </span>
      </div>
      {open && (
        <ul className="flex items-stretch gap-0.5 border-l border-line px-1.5 py-1" aria-label="Held back by the vault">
          <Stat Icon={ShieldBan} label="Blocked" value={sum.blocked} color="var(--accent-signal)" hint="Denied or aborted steps: dead ends that never became checkpoints" />
          <Stat Icon={KeyRound} label="Secrets kept" value={sum.secrets} color="var(--accent-signal)" hint="Secret or canary detections the shield kept off the wire" />
          <Stat Icon={Send} label="Intents held" value={sum.heldIntents} color="var(--semantic-staged)" hint="Mutating HTTP requests queued on uncommitted checkpoints, not sent" />
          <Stat Icon={GitCommitVertical} label="Checkpoints" value={sum.checkpoints} color="var(--semantic-branch)" hint="Content-addressed checkpoints across every branch" />
        </ul>
      )}
      <button type="button" className="flex w-6 items-center justify-center border-l border-line text-fg-3 hover:bg-hover hover:text-fg" onClick={toggle} aria-label={open ? "Collapse safety HUD" : "Expand safety HUD"} aria-expanded={open}>
        {open ? <ChevronsLeft size={12} aria-hidden="true" /> : <ChevronsRight size={12} aria-hidden="true" />}
      </button>
    </section>
  );
}
