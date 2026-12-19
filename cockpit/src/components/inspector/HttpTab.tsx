import type { IntentEntry } from "../../api/types";
import { shortHash, splitUrl } from "../../lib/format";
import { useStepIndex } from "../../state/derived";
import { CopyButton } from "../CopyButton";
import { Empty } from "./Empty";

const STATE = {
  staged: { label: "STAGED", color: "var(--semantic-staged)" },
  flushed: { label: "FLUSHED", color: "var(--semantic-commit)" },
  failed: { label: "FAILED", color: "var(--accent-signal)" },
} as const;

function IntentCard({ entry, side }: { entry: IntentEntry; side?: string }) {
  const { intentState } = useStepIndex();
  const i = entry.intent;
  const state = STATE[intentState.get(entry.intent_id) ?? "staged"];
  const { origin, path } = splitUrl(i.url);
  const methodColor = i.method === "DELETE" ? "var(--accent-signal)" : "var(--semantic-staged)";
  return (
    <li className="rounded-sm border border-line bg-canvas/60">
      <div className="flex items-center gap-2 border-b border-line px-3 py-2">
        <span className="badge h-5 px-1.5 font-semibold" style={{ color: methodColor, borderColor: `color-mix(in srgb, ${methodColor} 50%, transparent)` }}>
          {i.method}
        </span>
        <span className="min-w-0 flex-1 truncate font-mono text-xs" title={i.url}>
          <span className="text-fg-3">{origin}</span>
          <span className="text-fg">{path}</span>
        </span>
        {side && <span className="badge h-4 px-1">{side}</span>}
        <span className="badge h-5 px-1.5 font-semibold" style={{ color: state.color, borderColor: `color-mix(in srgb, ${state.color} 50%, transparent)` }}>
          {state.label}
        </span>
      </div>
      <dl className="grid grid-cols-[96px_1fr] items-baseline gap-x-3 gap-y-1.5 px-3 py-2.5 text-xs">
        <dt className="text-fg-3">Agent was told</dt>
        <dd className="font-mono">
          <span className="text-fg">{i.synthetic.status}</span> <span className="text-fg-3">synthetic response, nothing sent</span>
        </dd>
        <dt className="text-fg-3">Order</dt>
        <dd className="tnum font-mono text-fg-2">
          #{i.seq} · step {i.step_seq}
        </dd>
        <dt className="text-fg-3">Idempotency</dt>
        <dd className="flex min-w-0 items-center gap-1.5">
          <span className="truncate font-mono text-fg-2">{i.idempotency_key}</span>
          <CopyButton value={i.idempotency_key} label="Copy idempotency key" />
        </dd>
        <dt className="text-fg-3">Headers</dt>
        <dd className="min-w-0">
          {i.headers.length === 0 ? (
            <span className="text-fg-3">none</span>
          ) : (
            <ul className="space-y-0.5 font-mono text-2xs">
              {i.headers.map(([k, v], n) => (
                <li key={`${k}-${n}`} className="truncate" title={`${k}: ${v}`}>
                  <span className="text-fg-3">{k}:</span> <span className="text-fg-2">{v}</span>
                </li>
              ))}
            </ul>
          )}
        </dd>
        <dt className="text-fg-3">Body</dt>
        <dd className="font-mono text-2xs text-fg-2">{i.body ? `${shortHash(i.body, 16)} · ${i.media_type ?? "unknown type"}` : "empty"}</dd>
        <dt className="text-fg-3">Decision</dt>
        <dd className="font-mono text-2xs text-fg-3">{shortHash(i.decision, 16)}</dd>
      </dl>
    </li>
  );
}

export function HttpTab({ intents, onlyFrom, shared }: { intents: readonly IntentEntry[]; onlyFrom?: readonly IntentEntry[]; shared?: number }) {
  const { intentState } = useStepIndex();
  const all = [...(onlyFrom ?? []), ...intents];
  if (all.length === 0) {
    return <Empty title="No HTTP intents" body={shared ? `${shared} intent(s) are shared by both sides (staged before they diverged).` : "This step staged no outbound mutating requests."} />;
  }
  const pending = all.filter((e) => !intentState.has(e.intent_id)).length;
  return (
    <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-4">
      {pending > 0 && (
        <p className="border-l-2 border-staged pl-2.5 text-xs text-fg-2">
          <span className="text-fg">Nothing has been sent.</span> {pending === 1 ? "This request is" : `These ${pending} requests are`} held in the
          intent queue and flush in order only at commit.
        </p>
      )}
      {shared !== undefined && shared > 0 && <p className="text-2xs text-fg-3">{shared} shared intent(s) not shown: identical on both sides.</p>}
      <ul className="space-y-3">
        {onlyFrom?.map((e) => <IntentCard key={e.intent_id} entry={e} side="only in A" />)}
        {intents.map((e) => (
          <IntentCard key={e.intent_id} entry={e} side={onlyFrom ? "only in B" : undefined} />
        ))}
      </ul>
    </div>
  );
}
