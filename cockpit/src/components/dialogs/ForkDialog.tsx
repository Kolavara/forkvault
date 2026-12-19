import { GitFork } from "lucide-react";
import { useState, type FormEvent } from "react";
import { shortHash } from "../../lib/format";
import { fork } from "../../state/controller";
import { NO_BRANCHES, closeDialog, useCockpit } from "../../state/store";
import { ICON } from "../../lib/icon";
import { Modal } from "../Modal";

const NAME = /^[a-z0-9][a-z0-9._-]{0,62}$/; // BranchName (core/models)

export function ForkDialog({ from }: { from: string }) {
  const branches = useCockpit((s) => s.status?.branches ?? NO_BRANCHES);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const taken = branches.some((b) => b.name === name);
  const valid = NAME.test(name) && !taken;
  const label = from.startsWith("sha256:") ? `checkpoint ${shortHash(from)}` : `the head of ${from}`;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!valid) return;
    setBusy(true);
    const ok = await fork(name, from);
    setBusy(false);
    if (ok) closeDialog();
  };

  return (
    <Modal open title="Fork a branch" onClose={closeDialog} width={440}>
      <form onSubmit={(e) => void submit(e)}>
        <div className="space-y-3 px-4 py-4">
          <p className="text-sm text-fg-2">
            New branch from <span className="font-mono text-fg">{label}</span>. It gets its own workspace, database copy, and intent log.
          </p>
          <label className="block space-y-1.5">
            <span className="label">Branch name</span>
            <input className="input" value={name} onChange={(e) => setName(e.target.value.toLowerCase())} placeholder="e.g. try-retry-logic" spellCheck={false} autoComplete="off" data-autofocus aria-invalid={name !== "" && !valid} />
          </label>
          <p className={`text-2xs ${name && !valid ? "text-signal" : "text-fg-3"}`}>
            {taken ? "A branch with this name exists." : "Lowercase letters, digits, dot, dash, underscore; up to 63 characters."}
          </p>
        </div>
        <footer className="flex justify-end gap-2 border-t border-line px-4 py-3">
          <button type="button" className="ctl" onClick={closeDialog}>
            Cancel
          </button>
          <button type="submit" className="ctl ctl-primary" disabled={!valid || busy}>
            <GitFork {...ICON} />
            Fork
          </button>
        </footer>
      </form>
    </Modal>
  );
}
