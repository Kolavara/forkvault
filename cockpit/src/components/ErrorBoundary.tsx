import { Component, type ReactNode } from "react";
import { ApiError } from "../api/client";

interface Props {
  children: ReactNode;
  resetKey?: string;
  fallback?: (error: Error) => ReactNode;
}

/** Renders a structured failure (FV code + message) instead of a blank panel or a stack trace. */
export class ErrorBoundary extends Component<Props, { error: Error | null; key: string | undefined }> {
  override state = { error: null as Error | null, key: this.props.resetKey };

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  static getDerivedStateFromProps(props: Props, state: { error: Error | null; key: string | undefined }) {
    return props.resetKey !== state.key ? { error: null, key: props.resetKey } : null;
  }

  override render() {
    const { error } = this.state;
    if (!error) return this.props.children;
    if (this.props.fallback) return this.props.fallback(error);
    return <PanelError error={error} />;
  }
}

export function PanelError({ error }: { error: Error }) {
  const code = error instanceof ApiError ? error.code : "FV-UI";
  return (
    <div role="alert" className="m-4 rounded-sm border border-signal/40 bg-signal-tint p-3">
      <div className="font-mono text-2xs text-signal">{code}</div>
      <div className="mt-1 text-sm text-fg">{error.message}</div>
    </div>
  );
}

export function PanelLoading({ label }: { label: string }) {
  return (
    <div className="flex h-full min-h-24 items-center justify-center gap-2 text-xs text-fg-3" role="status">
      <span className="inline-block h-1.5 w-1.5 animate-pulse bg-fg-3" aria-hidden="true" />
      {label}
    </div>
  );
}
