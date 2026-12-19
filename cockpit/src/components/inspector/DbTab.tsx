import type { DbDelta, DbValue } from "../../api/types";
import { labelValue, pkLabel, type ValueLabel } from "../../lib/dbvalue";
import { Empty } from "./Empty";

const OP_STYLE: Record<DbDelta["op"], { label: string; color: string }> = {
  insert: { label: "INSERT", color: "var(--semantic-commit)" },
  update: { label: "UPDATE", color: "var(--text-primary)" },
  delete: { label: "DELETE", color: "var(--accent-signal)" },
  ddl: { label: "DDL", color: "var(--semantic-staged)" },
};

function Value({ v, tone }: { v: ValueLabel; tone?: "before" | "after" }) {
  const cls =
    tone === "before"
      ? "bg-signal/[0.1] text-fg-2 line-through decoration-signal/60"
      : tone === "after"
        ? "bg-commit/[0.1] text-fg"
        : v.kind === "null"
          ? "text-fg-3"
          : "text-fg";
  return (
    <span className={`inline-block max-w-full truncate rounded-xs px-1 align-bottom font-mono text-xs ${cls}`} title={v.text}>
      {v.text}
      {v.kind === "real" && <span className="ml-1 text-fg-3">real</span>}
    </span>
  );
}

function Columns({ row, tone }: { row: Record<string, DbValue> | null; tone?: "before" }) {
  if (!row) return null;
  return (
    <dl className="grid grid-cols-[minmax(80px,max-content)_1fr] gap-x-3 gap-y-0.5">
      {Object.entries(row).map(([col, v]) => (
        <div key={col} className="contents">
          <dt className="truncate font-mono text-2xs leading-[18px] text-fg-3">{col}</dt>
          <dd className="min-w-0">
            <Value v={labelValue(v)} tone={tone} />
          </dd>
        </div>
      ))}
    </dl>
  );
}

function Row({ d }: { d: DbDelta }) {
  const op = OP_STYLE[d.op];
  return (
    <li className="px-4 py-2.5">
      <div className="mb-1.5 flex items-center gap-2">
        <span className="badge h-4 px-1 font-semibold" style={{ color: op.color, borderColor: `color-mix(in srgb, ${op.color} 45%, transparent)` }}>
          {op.label}
        </span>
        <span className="truncate font-mono text-2xs text-fg-2" title={pkLabel(d.pk)}>
          {pkLabel(d.pk)}
        </span>
      </div>
      {d.op === "update" && (
        <dl className="grid grid-cols-[minmax(80px,max-content)_1fr] gap-x-3 gap-y-1">
          {d.changed_cols.map((col) => (
            <div key={col} className="contents">
              <dt className="truncate font-mono text-2xs leading-[18px] text-fg-3">{col}</dt>
              <dd className="flex min-w-0 flex-wrap items-center gap-1.5">
                <Value v={labelValue(d.before?.[col])} tone="before" />
                <span className="text-2xs text-fg-3" aria-label="becomes">
                  →
                </span>
                <Value v={labelValue(d.after?.[col])} tone="after" />
              </dd>
            </div>
          ))}
        </dl>
      )}
      {d.op === "insert" && <Columns row={d.after} />}
      {d.op === "delete" && <Columns row={d.before} tone="before" />}
      {d.op === "ddl" && d.ddl && (
        <div className="space-y-1">
          <div className="font-mono text-xs text-fg">
            {d.ddl.action} {d.ddl.object_type} {d.ddl.name}
          </div>
          {d.ddl.sql && <pre className="overflow-x-auto rounded-xs border border-line bg-canvas p-2 font-mono text-2xs text-fg-2">{d.ddl.sql}</pre>}
        </div>
      )}
    </li>
  );
}

export function DbTab({ rows }: { rows: readonly DbDelta[] }) {
  if (rows.length === 0) return <Empty title="No row changes" body="This step did not change any declared database." />;
  const groups = new Map<string, DbDelta[]>();
  for (const d of rows) groups.set(`${d.db}.${d.table}`, [...(groups.get(`${d.db}.${d.table}`) ?? []), d]);
  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      {[...groups].map(([key, ds]) => {
        const n = (op: DbDelta["op"]) => ds.filter((d) => d.op === op).length;
        const [db, table] = [ds[0]!.db, ds[0]!.table];
        return (
          <section key={key} className="border-b border-line">
            <h3 className="sticky top-0 z-[1] flex items-center justify-between border-b border-line bg-panel px-4 py-2">
              <span className="font-mono text-xs">
                <span className="text-fg-3">{db} · </span>
                <span className="text-fg">{table}</span>
              </span>
              <span className="tnum font-mono text-2xs">
                {n("insert") > 0 && <span className="text-commit">+{n("insert")} </span>}
                {n("update") > 0 && <span className="text-fg">~{n("update")} </span>}
                {n("delete") > 0 && <span className="text-signal">−{n("delete")} </span>}
                {n("ddl") > 0 && <span className="text-staged">ddl {n("ddl")}</span>}
              </span>
            </h3>
            <ul className="divide-y divide-line">
              {ds.map((d, i) => (
                <Row key={`${pkLabel(d.pk)}-${i}`} d={d} />
              ))}
            </ul>
          </section>
        );
      })}
    </div>
  );
}
