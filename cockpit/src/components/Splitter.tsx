import { useRef, type KeyboardEvent, type PointerEvent } from "react";
import { INSPECTOR } from "../lib/layout";

/** Vertical separator between stage and inspector. Drag, or focus and use arrow keys. */
export function Splitter({ width, onChange, onReset }: { width: number; onChange: (w: number) => void; onReset: () => void }) {
  const drag = useRef<{ x: number; w: number } | null>(null);
  const clamp = (w: number) => Math.round(Math.min(INSPECTOR.max, Math.max(INSPECTOR.min, w)));
  const down = (e: PointerEvent<HTMLDivElement>) => {
    e.currentTarget.setPointerCapture(e.pointerId);
    drag.current = { x: e.clientX, w: width };
  };
  const move = (e: PointerEvent) => {
    if (drag.current) onChange(clamp(drag.current.w - (e.clientX - drag.current.x)));
  };
  const key = (e: KeyboardEvent) => {
    if (e.key === "ArrowLeft") onChange(clamp(width + 24));
    else if (e.key === "ArrowRight") onChange(clamp(width - 24));
    else return;
    e.preventDefault();
  };
  return (
    <div
      role="separator"
      aria-orientation="vertical"
      aria-label="Resize inspector"
      aria-valuemin={INSPECTOR.min}
      aria-valuemax={INSPECTOR.max}
      aria-valuenow={width}
      tabIndex={0}
      className="group relative z-10 w-px shrink-0 cursor-col-resize bg-line outline-none"
      onPointerDown={down}
      onPointerMove={move}
      onPointerUp={() => (drag.current = null)}
      onDoubleClick={onReset}
      onKeyDown={key}
    >
      <span className="absolute inset-y-0 -left-[3px] -right-[3px] group-hover:bg-line-strong/60 group-focus-visible:bg-fg/40" aria-hidden="true" />
    </div>
  );
}
