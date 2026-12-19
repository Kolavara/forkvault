import { ArrowUpToLine, LifeBuoy, TriangleExclamationPoint } from "lucide-react";
import { Suspense, use, useState } from "react";
import { ApiError } from "../../api/client";
import type { CommitResponse, DiffResponse } from "../../api/types";
import { fmtBytes, shortHash, splitUrl } from "../../lib/format";
import { api, commit, recover } from "../../state/controller";
import { useStepIndex } from "../../state/derived";
import { resource } from "../../state/resource";
import { closeDialog, useCockpit } from "../../state/store";
import { ErrorBoundary, PanelLoading } from "../ErrorBoundary";
import { ICON } from "../../lib/icon";
import { Modal } from "../Modal";

const OP_GLYPH = { add: "A", modify: "M", delete: "D", mode: "P" } as const;

function Plan({ branch, baseline, head }: { branch: string; baseline: string; head: string }) {
  const { comparison: c } = use(resource<DiffResponse>(`plan:${baseline}:${head}`, () => api().diff(baseline, head, false)));
  const requiresApproval = useCockpit((s) => s.status?.policy.commit_requires_approval ?? true);
  const partial = useStepIndex().partialBranches.has(branch);
  const [state, setState] = useState<{ busy: boolean; result: CommitResponse | null; error: ApiError | null }>({ busy: false, result: null, error: null });
  const intents = [...c.http_only_in_to].sort((x, y) => x.intent.seq - y.intent.seq);
  const tables = new Map<string, { insert: number; update: number; delete: number; ddl: number }>();
  for (const d of c.db) {
    const key = `${d.db}.${d.table}`;
    const t = tables.get(key) ?? { insert: 0, update: 0, delete: 0, ddl: 0 };
    t[d.op] += 1;
    tables.set(key, t);
  }
  const empty = c.files.length === 0 && c.db.length === 0 && intents.length === 0;

  const run = async () => {
    setState({ busy: true, result: null, error: null });
    const out = await commit(branch);
    if (out instanceof ApiError) setState({ busy: false, result: null, error: out });
    else setState({ busy: false, result: out, error: null });
  };

  if (state.result) {
    const r = state.result;
    return (
      <div className="space-y-3 px-4 py-4">
        <div className="flex items-center gap-2 text-sm font-medium text-commit">Committed</div>
        <dl className="grid grid-cols-[110px_1fr] gap-y-1 font-mono text-xs">
          <dt className="text-fg-3">commit</dt>
          <dd className="text-fg">{r.commit_id}</dd>
          <dt className="text-fg-3">new baseline</dt>
          <dd className="text-fg">{shortHash(r.new_baseline, 16)}</dd>
          <dt className="text-fg-3">intents sent</dt>
          <dd className="text-fg">{r.flushed.length}</dd>
          {Object.entries(r.touched).map(([surface, items]) => (
            <div key={surface} className="contents">
              <dt className="text-fg-3">{surface}</dt>
              <dd className="truncate text-fg-2">{items.length ? items.join(", ") : "—"}</dd>
            </div>
          ))}
        </dl>
        <div className="flex justify-end">
          <button type="button" className="ctl" onClick={closeDialog} data-autofocus>
            Close
          </button>
        </div>
      </div>
    );
  }

  return (
    <>
      <div className="min-h-0 flex-1 space-y-4 overflow-y-auto px-4 py-4">
        <p className="text-sm text-fg-2">
          Applying <span className="font-mono text-fg">{branch}</span> ({shortHash(head)}) onto the live project at baseline{" "}
          <span className="font-mono text-fg">{shortHash(baseline)}</span>. This is the only path that touches the live world.
        </p>
        {partial && (
          <div role="alert" className="flex items-start gap-2 rounded-sm border border-signal/50 bg-signal-tint px-3 py-2 text-xs text-fg">
            <TriangleExclamationPoint size={14} strokeWidth={1.5} className="mt-px shrink-0 text-signal" aria-hidden="true" />
            <span className="min-w-0 flex-1">
              The last commit of <span className="font-mono">{branch}</span> ended <span className="font-mono">COMMIT_PARTIAL</span>: some requests were
              sent, others are still pending. Resolve its journal with Recover before committing again.
            </span>
            <button type="button" className="ctl ctl-danger shrink-0" onClick={() => void recover(branch)}>
              <LifeBuoy {...ICON} />
              Recover
            </button>
          </div>
        )}
        {empty && <p className="text-sm text-fg-3">Nothing to apply: the branch head matches the baseline.</p>}
        {c.files.length > 0 && (
          <section>
            <h3 className="label mb-1.5">Files · {c.files.length}</h3>
            <ul className="max-h-36 space-y-0.5 overflow-y-auto rounded-xs border border-line bg-canvas px-2 py-1.5 font-mono text-xs">
              {c.files.map((f) => (
                <li key={f.path} className="flex gap-2">
                  <span className={f.op === "add" ? "text-commit" : f.op === "delete" ? "text-signal" : "text-fg-2"}>{OP_GLYPH[f.op]}</span>
                  <span className="truncate text-fg">{f.path}</span>
                  {f.binary && <span className="ml-auto text-fg-3">{fmtBytes(f.size_after)}</span>}
                </li>
              ))}
            </ul>
          </section>
        )}
        {tables.size > 0 && (
          <section>
            <h3 className="label mb-1.5">Database rows · {c.db.length}</h3>
            <ul className="space-y-0.5 rounded-xs border border-line bg-canvas px-2 py-1.5 font-mono text-xs">
              {[...tables].map(([t, n]) => (
                <li key={t} className="tnum flex gap-3">
                  <span className="min-w-0 flex-1 truncate text-fg">{t}</span>
                  {n.insert > 0 && <span className="text-commit">+{n.insert}</span>}
                  {n.update > 0 && <span className="text-fg">~{n.update}</span>}
                  {n.delete > 0 && <span className="text-signal">−{n.delete}</span>}
                  {n.ddl > 0 && <span className="text-staged">ddl {n.ddl}</span>}
                </li>
              ))}
            </ul>
          </section>
        )}
        {intents.length > 0 && (
          <section>
            <h3 className="label mb-1.5">HTTP requests that will be sent for real, in this order · {intents.length}</h3>
            <ol className="space-y-0.5 rounded-xs border border-staged/40 bg-canvas px-2 py-1.5 font-mono text-xs">
              {intents.map((e, i) => {
                const { origin, path } = splitUrl(e.intent.url);
                return (
                  <li key={e.intent_id} className="tnum flex gap-2">
                    <span className="w-4 text-right text-fg-3">{i + 1}</span>
                    <span className={`w-14 ${e.intent.method === "DELETE" ? "text-signal" : "text-staged"}`}>{e.intent.method}</span>
                    <span className="min-w-0 truncate">
                      <span className="text-fg-3">{origin}</span>
                      <span className="text-fg">{path}</span>
                    </span>
                  </li>
                );
              })}
            </ol>
            {intents.length > 1 && (
              <p className="mt-2 flex gap-2 border-l-2 border-staged pl-2.5 text-xs text-fg-2">
                <TriangleExclamationPoint size={14} strokeWidth={1.5} className="mt-px shrink-0 text-staged" aria-hidden="true" />
                <span>
                  HTTP has no rollback. Files and rows apply first; requests then go out one by one with their idempotency keys. If a request fails after
                  earlier ones succeeded, the outcome is <span className="font-mono text-fg">COMMIT_PARTIAL</span>: what was sent stays sent, the rest stays pending,
                  and Recover resolves the journal.
                </span>
              </p>
            )}
          </section>
        )}
        <p className="text-xs text-fg-3">
          Drift check: if the live files or rows changed since the baseline, the commit aborts and nothing is applied.
          {requiresApproval && " The policy requires approval for commits; confirming here records your approval."}
        </p>
        {state.error && (
          <div role="alert" className="rounded-sm border border-signal/50 bg-signal-tint px-3 py-2">
            <div className="font-mono text-2xs text-signal">{state.error.code}</div>
            <div className="mt-0.5 text-sm text-fg">{state.error.message}</div>
          </div>
        )}
      </div>
      <footer className="flex shrink-0 items-center justify-end gap-2 border-t border-line px-4 py-3">
        <button type="button" className="ctl" onClick={closeDialog} data-autofocus>
          Cancel
        </button>
        <button type="button" className="ctl ctl-primary" onClick={() => void run()} disabled={state.busy || empty}>
          <ArrowUpToLine {...ICON} />
          {state.busy ? "Committing" : intents.length ? `Commit and send ${intents.length} request${intents.length === 1 ? "" : "s"}` : "Commit to live"}
        </button>
      </footer>
    </>
  );
}

export function CommitDialog({ branch }: { branch: string }) {
  const dag = useCockpit((s) => s.dag);
  const head = useCockpit((s) => s.status?.branches.find((b) => b.name === branch)?.head);
  return (
    <Modal open title={`Commit ${branch}: flight check`} onClose={closeDialog} width={600}>
      {dag && head ? (
        <ErrorBoundary resetKey={head}>
          <Suspense fallback={<PanelLoading label="Computing the commit plan" />}>
            <Plan branch={branch} baseline={dag.baseline} head={head} />
          </Suspense>
        </ErrorBoundary>
      ) : (
        <PanelLoading label="Loading branch" />
      )}
    </Modal>
  );
}
