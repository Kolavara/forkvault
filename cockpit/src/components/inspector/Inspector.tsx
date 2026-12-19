import { GitCompareArrows, ShieldBan } from "lucide-react";
import { Suspense, use, useState } from "react";
import type { DiffResponse, NodeDetail } from "../../api/types";
import { committedSet } from "../../lib/graph";
import { fmtClock, fmtCount, shortHash } from "../../lib/format";
import { api } from "../../state/controller";
import { useGraph, useStepIndex } from "../../state/derived";
import { resource } from "../../state/resource";
import { useCockpit } from "../../state/store";
import { ErrorBoundary, PanelLoading } from "../ErrorBoundary";
import { DbTab } from "./DbTab";
import { jumpTo } from "../../state/navigation";
import { Digest, NodeHeader } from "./Header";
import { FilesTab } from "./FilesTab";
import { HttpTab } from "./HttpTab";
import { ShieldTab } from "./ShieldTab";
import { Tabs } from "./Tabs";

type TabId = "files" | "db" | "http" | "shield";

const nodeDetail = (id: string) => resource<NodeDetail>(`node:${id}`, () => api().node(id));
const diffOf = (from: string, to: string) => resource<DiffResponse>(`diff:${from}:${to}`, () => api().diff(from, to, true));
const NO_DIFF: Promise<DiffResponse | null> = Promise.resolve(null);

function NodePanel({ id }: { id: string }) {
  const detail = use(nodeDetail(id));
  const parent = detail.summary.parent;
  const diff = use(parent ? diffOf(parent, id) : NO_DIFF);
  const dag = useCockpit((s) => s.dag);
  const { byNode } = useStepIndex();
  const trace = byNode.get(id) ?? null;
  const [tab, setTab] = useState<TabId>("files");
  const shieldAlert = detail.summary.alerts.critical > 0 || detail.decisions.some((d) => d.effect === "deny");
  const committed = dag ? committedSet(dag).has(id) : false;
  return (
    <>
      <NodeHeader s={detail.summary} committed={committed} />
      <Tabs
        group="node"
        value={tab}
        onChange={setTab}
        tabs={[
          { id: "files", label: "Files", count: detail.files.length },
          { id: "db", label: "Database", count: detail.db.length },
          { id: "http", label: "HTTP", count: detail.intents.length },
          { id: "shield", label: "Shield & Proc", count: detail.decisions.length, alert: shieldAlert },
        ]}
      />
      <div id="node-panel" role="tabpanel" aria-labelledby={`node-tab-${tab}`} className="flex min-h-0 flex-1 flex-col">
        {tab === "files" && <FilesTab files={detail.files} patches={diff?.patches ?? {}} />}
        {tab === "db" && <DbTab rows={detail.db} />}
        {tab === "http" && <HttpTab intents={detail.intents} />}
        {tab === "shield" && <ShieldTab decisions={detail.decisions} trace={trace} />}
      </div>
    </>
  );
}

function ComparePanel({ a, b }: { a: string; b: string }) {
  const { comparison: c, patches } = use(diffOf(a, b));
  const [tab, setTab] = useState<Exclude<TabId, "shield">>("files");
  const httpCount = c.http_only_in_from.length + c.http_only_in_to.length;
  return (
    <>
      <header className="shrink-0 space-y-2 border-b border-line px-4 pb-3 pt-3.5">
        <div className="flex items-center gap-2">
          <GitCompareArrows size={15} strokeWidth={1.5} className="text-fg-3" aria-hidden="true" />
          <h2 className="text-[15px] font-semibold tracking-[-0.01em]">Compare</h2>
          <span className="text-xs text-fg-3">what changes going from A to B</span>
        </div>
        <dl className="grid grid-cols-[22px_1fr] items-center gap-x-2 gap-y-1 font-mono text-xs">
          <dt className="flex h-4 w-4 items-center justify-center rounded-xs bg-fg text-2xs font-semibold text-canvas">A</dt>
          <dd>
            <button type="button" className="text-fg hover:underline" onClick={() => jumpTo(a)}>
              {shortHash(a, 16)}
            </button>
          </dd>
          <dt className="flex h-4 w-4 items-center justify-center rounded-xs bg-fg text-2xs font-semibold text-canvas">B</dt>
          <dd>
            <button type="button" className="text-fg hover:underline" onClick={() => jumpTo(b)}>
              {shortHash(b, 16)}
            </button>
          </dd>
        </dl>
        <div className="text-2xs text-fg-3">
          merge base{" "}
          {c.merge_base ? (
            <button type="button" className="font-mono text-fg-2 hover:text-fg" onClick={() => jumpTo(c.merge_base!)}>
              {shortHash(c.merge_base)}
            </button>
          ) : (
            "none"
          )}
          {c.http_shared > 0 && <span> · {c.http_shared} shared intent(s)</span>}
        </div>
      </header>
      <Tabs
        group="cmp"
        value={tab}
        onChange={setTab}
        tabs={[
          { id: "files", label: "Files", count: c.files.length },
          { id: "db", label: "Database", count: c.db.length },
          { id: "http", label: "HTTP", count: httpCount },
        ]}
      />
      <div id="cmp-panel" role="tabpanel" className="flex min-h-0 flex-1 flex-col">
        {tab === "files" && <FilesTab files={c.files} patches={patches ?? {}} />}
        {tab === "db" && <DbTab rows={c.db} />}
        {tab === "http" && <HttpTab intents={c.http_only_in_to} onlyFrom={c.http_only_in_from} shared={c.http_shared} />}
      </div>
    </>
  );
}

function AttemptPanel({ id }: { id: string }) {
  const graph = useGraph();
  const g = graph?.byId.get(id);
  const a = g?.attempt;
  const parent = graph?.edges.find((e) => e.target === id)?.source ?? null;
  if (!a) return <Overview />;
  return (
    <>
      <header className="shrink-0 space-y-2 border-b border-line px-4 pb-3 pt-3.5">
        <div className="flex items-center gap-2">
          <ShieldBan size={15} strokeWidth={1.5} className="text-signal" aria-hidden="true" />
          <h2 className="text-[15px] font-semibold tracking-[-0.01em] text-signal">{a.secret ? "Shield blocked this step" : a.kind === "aborted" ? "Step aborted" : "Step denied"}</h2>
          <span className="ml-auto badge h-5 border-signal/60 text-signal">{a.code}</span>
        </div>
        {a.action && (
          <div className="truncate font-mono text-sm text-fg" title={`${a.action.kind} ${a.action.target}`}>
            <span className="text-fg-3">{a.action.kind} </span>
            {a.action.target}
          </div>
        )}
        <p className="text-sm text-fg">{a.reason}</p>
        <p className="text-xs text-fg-2">
          No checkpoint was created and the workspace was reverted. The branch head did not move{a.secret ? ", and nothing reached the network" : ""}.
        </p>
        <div className="tnum flex flex-wrap gap-x-3 text-2xs text-fg-3">
          <span className="font-mono text-fg-2">{a.branch}</span>
          <span>step {a.stepSeq}</span>
          <span className="font-mono">{fmtClock(a.ts)}</span>
          {parent && (
            <button type="button" className="font-mono text-fg-2 hover:text-fg" onClick={() => jumpTo(parent)}>
              from {shortHash(parent)}
            </button>
          )}
          {a.ruleId && <span className="font-mono">{a.ruleId}</span>}
        </div>
      </header>
      <ShieldTab decisions={null} trace={a.trace} />
    </>
  );
}

function Overview() {
  const status = useCockpit((s) => s.status);
  const dag = useCockpit((s) => s.dag);
  const { attempts } = useStepIndex();
  if (!status || !dag) return <PanelLoading label="Loading vault" />;
  const staged = dag.nodes.filter((n) => !committedSet(dag).has(n.node_id)).reduce((sum, n) => sum + n.intents_added, 0);
  const rows: [string, string][] = [
    ["Project", status.project],
    ["Run", status.run_id],
    ["Branches", String(status.branches.length)],
    ["Checkpoints", fmtCount(dag.nodes.length)],
    ["Uncommitted HTTP intents", String(staged)],
    ["Blocked attempts", String(attempts.length)],
    ["Commands default", status.policy.commands_default],
    ["HTTP mutating", status.policy.http_mutating_mode],
    ["Commit approval", status.policy.commit_requires_approval ? "required" : "not required"],
  ];
  return (
    <div className="space-y-4 px-4 py-4">
      <div>
        <h2 className="text-[15px] font-semibold tracking-[-0.01em]">Vault</h2>
        <p className="mt-1 text-xs text-fg-2">Select a checkpoint to inspect its files, rows, HTTP intents, and shield activity. Shift+click two checkpoints to compare them.</p>
      </div>
      <div>
        <div className="label mb-1">Baseline (live world)</div>
        <Digest id={dag.baseline} />
      </div>
      <dl className="grid grid-cols-[1fr_auto] gap-y-1.5 text-xs">
        {rows.map(([k, v]) => (
          <div key={k} className="contents">
            <dt className="text-fg-3">{k}</dt>
            <dd className="tnum text-right font-mono text-fg-2">{v}</dd>
          </div>
        ))}
      </dl>
      <div>
        <div className="label mb-1">Policy digest</div>
        <Digest id={status.policy.policy_digest} />
      </div>
    </div>
  );
}

export function Inspector() {
  const selection = useCockpit((s) => s.selection);
  const compare = useCockpit((s) => s.compare);
  let key = "overview";
  let body = <Overview />;
  if (compare.a && compare.b) {
    key = `cmp:${compare.a}:${compare.b}`;
    body = <ComparePanel a={compare.a} b={compare.b} />;
  } else if (selection?.kind === "attempt") {
    key = selection.id;
    body = <AttemptPanel id={selection.id} />;
  } else if (selection?.kind === "node") {
    key = selection.id;
    body = <NodePanel id={selection.id} />;
  }
  return (
    <aside className="flex h-full min-w-0 flex-col bg-panel" aria-label="Inspector">
      <ErrorBoundary resetKey={key}>
        <Suspense fallback={<PanelLoading label="Loading checkpoint" />}>
          <div key={key} className="flex min-h-0 flex-1 flex-col">
            {body}
          </div>
        </Suspense>
      </ErrorBoundary>
    </aside>
  );
}
