import { X } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import { dismissToast, useCockpit } from "../state/store";
import { ICON } from "../lib/icon";

const TONE = { ok: "var(--semantic-commit)", error: "var(--accent-signal)", info: "var(--text-secondary)" } as const;

export function Toasts() {
  const toasts = useCockpit((s) => s.toasts);
  return (
    <div className="pointer-events-none fixed bottom-10 right-3 z-[60] flex w-[340px] flex-col gap-2" aria-live="polite">
      <AnimatePresence initial={false}>
        {toasts.map((t) => (
          <motion.div
            key={t.id}
            layout
            initial={{ opacity: 0, x: 12 }}
            animate={{ opacity: 1, x: 0 }}
            exit={{ opacity: 0, x: 12 }}
            transition={{ type: "spring", stiffness: 520, damping: 40 }}
            className="pointer-events-auto rounded-sm border border-line-strong border-l-2 bg-elevated px-3 py-2"
            style={{ borderLeftColor: TONE[t.tone], boxShadow: "var(--shadow-float)" }}
            role={t.tone === "error" ? "alert" : "status"}
          >
            <div className="flex items-start gap-2">
              <div className="min-w-0 flex-1">
                <div className="text-sm text-fg">{t.title}</div>
                {t.code && <div className="font-mono text-2xs text-signal">{t.code}</div>}
                {t.detail && <div className="mt-0.5 text-xs text-fg-2">{t.detail}</div>}
              </div>
              <button type="button" className="text-fg-3 hover:text-fg" onClick={() => dismissToast(t.id)} aria-label="Dismiss">
                <X {...ICON} size={12} />
              </button>
            </div>
          </motion.div>
        ))}
      </AnimatePresence>
    </div>
  );
}
