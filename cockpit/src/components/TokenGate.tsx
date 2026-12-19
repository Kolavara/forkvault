import { KeyRound } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { probeHealth } from "../api/client";
import type { Health } from "../api/types";
import { ICON } from "../lib/icon";
import { Mark } from "./Mark";

const REASONS = {
  missing: null,
  rejected: "The server rejected this token. A new token is printed on every launch.",
  forbidden: "The server refused this page's origin. Open the Cockpit URL that forkvault serve prints.",
} as const;

export function TokenGate({ reason, onSubmit }: { reason: keyof typeof REASONS | null; onSubmit: (token: string) => void }) {
  const [token, setToken] = useState("");
  const [health, setHealth] = useState<Health | null | undefined>(undefined);

  useEffect(() => {
    let live = true;
    void probeHealth().then((h) => live && setHealth(h));
    return () => {
      live = false;
    };
  }, []);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (token.trim()) onSubmit(token.trim());
  };
  const message = reason ? REASONS[reason] : null;

  return (
    <main className="dot-matrix flex h-full items-center justify-center">
      <form onSubmit={submit} className="w-[420px] rounded-md border border-line-strong bg-panel" aria-labelledby="gate-title">
        <div className="flex items-center gap-2.5 border-b border-line px-5 py-4">
          <Mark size={22} />
          <h1 id="gate-title" className="text-[15px] font-semibold tracking-[-0.01em]">
            ForkVault Cockpit
          </h1>
        </div>
        <div className="space-y-4 px-5 py-5">
          <dl className="grid grid-cols-[72px_1fr] gap-y-1.5 text-xs">
            <dt className="text-fg-3">Server</dt>
            <dd className="font-mono text-fg-2">{window.location.host}</dd>
            <dt className="text-fg-3">API</dt>
            <dd className="flex items-center gap-1.5 font-mono">
              <span
                aria-hidden="true"
                className="inline-block h-1.5 w-1.5"
                style={{ background: health ? "var(--semantic-commit)" : health === null ? "var(--accent-signal)" : "var(--line-tick)" }}
              />
              <span className={health ? "text-fg-2" : "text-fg-3"}>
                {health === undefined ? "checking" : health ? `reachable · v${health.version}` : "not reachable"}
              </span>
            </dd>
          </dl>
          <label className="block space-y-1.5">
            <span className="label">Bearer token</span>
            <input
              className="input"
              type="password"
              autoComplete="off"
              spellCheck={false}
              value={token}
              onChange={(e) => setToken(e.target.value)}
              placeholder="printed by forkvault serve"
              aria-invalid={reason === "rejected"}
              autoFocus
            />
          </label>
          {message && (
            <p role="alert" className="border-l-2 border-signal pl-2.5 text-xs text-fg">
              {message}
            </p>
          )}
          <p className="text-xs text-fg-3">
            Or open the URL from <code className="font-mono text-fg-2">forkvault serve</code>. The token in its
            fragment never reaches the server logs and is removed from the address bar.
          </p>
        </div>
        <div className="flex justify-end border-t border-line px-5 py-3">
          <button type="submit" className="ctl ctl-primary" disabled={!token.trim()}>
            <KeyRound {...ICON} />
            Connect
          </button>
        </div>
      </form>
    </main>
  );
}
