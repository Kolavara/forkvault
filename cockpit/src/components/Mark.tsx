/** ForkVault mark: a fork inside a vault frame. The single vermilion square is the gate. */
export function Mark({ size = 20 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 20 20" aria-hidden="true" className="shrink-0" style={{ filter: "drop-shadow(0 0 6px rgb(76 214 255 / 0.35))" }}>
      <defs>
        <linearGradient id="fv-mark-frame" x1="0" y1="0" x2="20" y2="20" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="var(--brand-a)" />
          <stop offset="1" stopColor="var(--brand-b)" />
        </linearGradient>
      </defs>
      <rect x="0.75" y="0.75" width="18.5" height="18.5" rx="4.5" fill="rgb(124 140 255 / 0.08)" stroke="url(#fv-mark-frame)" strokeWidth="1.5" />
      <path d="M10 16V10.5M10 10.5L5.75 5.5M10 10.5L14.25 5.5" fill="none" stroke="var(--text-primary)" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" />
      <rect x="12.6" y="3.1" width="3.6" height="3.6" rx="0.8" fill="var(--accent-signal)" />
    </svg>
  );
}
