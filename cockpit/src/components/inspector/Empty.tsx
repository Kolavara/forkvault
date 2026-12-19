export function Empty({ title, body }: { title: string; body?: string }) {
  return (
    <div className="px-4 py-6">
      <div className="text-sm text-fg-2">{title}</div>
      {body && <p className="mt-1 max-w-[52ch] text-xs text-fg-3">{body}</p>}
    </div>
  );
}

export function Section({ title, meta, children }: { title: string; meta?: string; children: React.ReactNode }) {
  return (
    <section className="border-b border-line px-4 py-3 last:border-b-0">
      <h3 className="mb-2 flex items-baseline justify-between">
        <span className="label">{title}</span>
        {meta && <span className="tnum font-mono text-2xs text-fg-3">{meta}</span>}
      </h3>
      {children}
    </section>
  );
}
