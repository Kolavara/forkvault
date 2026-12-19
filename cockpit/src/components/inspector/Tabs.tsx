import { motion, useReducedMotion } from "motion/react";
import { useRef, type KeyboardEvent } from "react";

export interface TabDef<T extends string> {
  id: T;
  label: string;
  count?: number;
  alert?: boolean;
}

/** Underline tabs with a shared-element indicator. Arrow keys move between tabs (WAI-ARIA). */
export function Tabs<T extends string>({ tabs, value, onChange, group }: { tabs: TabDef<T>[]; value: T; onChange: (id: T) => void; group: string }) {
  const reduce = useReducedMotion();
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const onKey = (e: KeyboardEvent, i: number) => {
    const delta = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
    if (!delta) return;
    e.preventDefault();
    const next = (i + delta + tabs.length) % tabs.length;
    const tab = tabs[next];
    if (tab) onChange(tab.id);
    refs.current[next]?.focus();
  };
  return (
    <div role="tablist" className="flex h-9 shrink-0 items-stretch gap-5 border-b border-line px-4">
      {tabs.map((t, i) => {
        const active = t.id === value;
        return (
          <button
            key={t.id}
            ref={(el) => {
              refs.current[i] = el;
            }}
            role="tab"
            type="button"
            id={`${group}-tab-${t.id}`}
            aria-selected={active}
            aria-controls={`${group}-panel`}
            tabIndex={active ? 0 : -1}
            className={`relative flex items-center gap-1.5 text-sm ${active ? "text-fg" : "text-fg-2 hover:text-fg"}`}
            onClick={() => onChange(t.id)}
            onKeyDown={(e) => onKey(e, i)}
          >
            {t.label}
            {t.count !== undefined && (
              <span className={`tnum font-mono text-2xs ${t.alert ? "text-signal" : t.count ? "text-fg-2" : "text-fg-3"}`}>{t.count}</span>
            )}
            {active && (
              <motion.span
                layoutId={`${group}-underline`}
                className="absolute inset-x-0 -bottom-px h-[2px] bg-fg"
                transition={reduce ? { duration: 0 } : { type: "spring", stiffness: 640, damping: 44 }}
              />
            )}
          </button>
        );
      })}
    </div>
  );
}
