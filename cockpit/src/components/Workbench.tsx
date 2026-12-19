import { useState } from "react";
import { useKeyboard } from "../hooks/useKeyboard";
import { useCockpit } from "../state/store";
import { CommandPalette } from "./CommandPalette";
import { CommitDialog } from "./dialogs/CommitDialog";
import { ForkDialog } from "./dialogs/ForkDialog";
import { RollbackDialog } from "./dialogs/RollbackDialog";
import { Inspector } from "./inspector/Inspector";
import { INSPECTOR } from "../lib/layout";
import { Splitter } from "./Splitter";
import { Stage } from "./stage/Stage";
import { TelemetryConsole } from "./TelemetryConsole";
import { Toasts } from "./Toasts";
import { TopBar } from "./TopBar";

const KEY = "forkvault.inspector";

function defaultWidth(): number {
  return Math.round(Math.min(INSPECTOR.max, Math.max(INSPECTOR.min, window.innerWidth * 0.42)));
}

function savedWidth(): number {
  const saved = Number(localStorage.getItem(KEY));
  return saved >= INSPECTOR.min && saved <= INSPECTOR.max ? saved : defaultWidth();
}

export function Workbench() {
  useKeyboard();
  const dialog = useCockpit((s) => s.dialog);
  const [width, setWidth] = useState(savedWidth);
  const resize = (w: number) => {
    setWidth(w);
    localStorage.setItem(KEY, String(w));
  };
  return (
    <div className="flex h-full min-w-[1180px] flex-col">
      <TopBar />
      <main className="flex min-h-0 flex-1">
        <div className="relative min-w-0 flex-1 bg-canvas">
          <div className="aurora pointer-events-none absolute inset-0" aria-hidden="true" />
          <Stage />
        </div>
        <Splitter
          width={width}
          onChange={resize}
          onReset={() => {
            localStorage.removeItem(KEY);
            setWidth(defaultWidth());
          }}
        />
        <div className="min-h-0 shrink-0" style={{ width }}>
          <Inspector />
        </div>
      </main>
      <TelemetryConsole />
      <Toasts />
      <CommandPalette />
      {dialog?.kind === "commit" && <CommitDialog branch={dialog.branch} />}
      {dialog?.kind === "fork" && <ForkDialog from={dialog.from} />}
      {dialog?.kind === "rollback" && <RollbackDialog branch={dialog.branch} target={dialog.target} />}
    </div>
  );
}
