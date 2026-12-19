import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { X } from "lucide-react";
import { useEffect, useRef, type ReactNode } from "react";
import { ICON } from "../lib/icon";

interface ModalProps {
  open: boolean;
  title: string;
  onClose: () => void;
  children: ReactNode;
  width?: number;
  tone?: "default" | "danger";
}

/** Focus-trapping dialog. Restores focus to the opener on close. Esc is handled globally. */
export function Modal({ open, title, onClose, children, width = 560, tone = "default" }: ModalProps) {
  const reduce = useReducedMotion();
  const panel = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const opener = document.activeElement as HTMLElement | null;
    const el = panel.current;
    const first = el?.querySelector<HTMLElement>("[data-autofocus]") ?? el?.querySelector<HTMLElement>("button, input");
    first?.focus();
    const trap = (e: KeyboardEvent) => {
      if (e.key !== "Tab" || !el) return;
      const items = [...el.querySelectorAll<HTMLElement>("button:not(:disabled), input, [tabindex='0'], a[href]")];
      const head = items[0];
      const tail = items.at(-1);
      if (!head || !tail) return;
      if (e.shiftKey && document.activeElement === head) {
        e.preventDefault();
        tail.focus();
      } else if (!e.shiftKey && document.activeElement === tail) {
        e.preventDefault();
        head.focus();
      }
    };
    document.addEventListener("keydown", trap);
    return () => {
      document.removeEventListener("keydown", trap);
      opener?.focus?.();
    };
  }, [open]);

  return (
    <AnimatePresence>
      {open && (
        <motion.div
          className="fixed inset-0 z-50 flex items-start justify-center bg-black/60 pt-[12vh]"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: reduce ? 0 : 0.12 }}
          onMouseDown={(e) => e.target === e.currentTarget && onClose()}
        >
          <motion.div
            ref={panel}
            role="dialog"
            aria-modal="true"
            aria-label={title}
            className="flex max-h-[76vh] flex-col rounded-md border bg-panel"
            style={{ width, borderColor: tone === "danger" ? "var(--accent-signal)" : "var(--border-strong)", boxShadow: "var(--shadow-float)" }}
            initial={reduce ? false : { opacity: 0, y: 8, scale: 0.99 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={reduce ? { opacity: 0 } : { opacity: 0, y: 4, scale: 0.995 }}
            transition={{ type: "spring", stiffness: 520, damping: 38, mass: 0.7 }}
          >
            <header className="flex h-11 shrink-0 items-center justify-between border-b border-line pl-4 pr-2">
              <h2 className="panel-title">{title}</h2>
              <button type="button" className="ctl ctl-icon border-transparent bg-transparent" onClick={onClose} aria-label="Close">
                <X {...ICON} />
              </button>
            </header>
            {children}
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}
