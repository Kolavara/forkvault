/** ForkVault mark: a fork inside a vault frame. The single vermilion square is the gate. */
export function Mark({ size = 20 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 20 20" aria-hidden="true" className="shrink-0">
      <rect x="0.5" y="0.5" width="19" height="19" rx="2.5" fill="none" stroke="var(--border-strong)" />
      <path d="M10 16.5V10.5M10 10.5L5.5 5M10 10.5L14.5 5" fill="none" stroke="var(--text-primary)" strokeWidth="1.75" strokeLinecap="square" />
      <rect x="12.75" y="3.25" width="3.5" height="3.5" fill="var(--accent-signal)" />
    </svg>
  );
}
