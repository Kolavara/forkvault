// The active stage engine (2D or 3D) registers its camera controls here, so keyboard shortcuts
// and the palette can fit/focus without knowing which engine is mounted.
export interface StageControls {
  fit(): void;
  focus(id: string): void;
}

const noop: StageControls = { fit: () => undefined, focus: () => undefined };
let current: StageControls = noop;

export function registerStage(controls: StageControls): () => void {
  current = controls;
  return () => {
    if (current === controls) current = noop;
  };
}

export function stage(): StageControls {
  return current;
}
