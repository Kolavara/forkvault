import { Undo2 } from "lucide-react";
import { useState } from "react";
import { lineage } from "../../lib/graph";
import { shortHash } from "../../lib/format";
import { rollback } from "../../state/controller";
import { closeDialog, useCockpit } from "../../state/store";
import { ICON } from "../../lib/icon";
import { Modal } from "../Modal";

export function RollbackDialog({ branch, target }: { branch: string; target: string }) {
  const dag = useCockpit((s) => s.dag);
  const head = useCockpit((s) => s.status?.branches.find((b) => b.name === branch)?.head);
  const [busy, setBusy] = useState(false);
  const inLineage = dag && head ? lineage(dag, head) : new Set<string>();
  const discarded = dag && head ? dag.nodes.filter((n) => inLineage.has(n.node_id) && !lineage(dag, target).has(n.node_id)) : [];
  const intents = discarded.reduce((sum, n) => sum + n.intents_added, 0);

  const go = async () => {
    setBusy(true);
    const ok = await rollback(branch, target);
    setBusy(false);
    if (ok) closeDialog();
  };

  return (
    <Modal open title={`Roll back ${branch}`} onClose={closeDialog} width={460}>
      <div className="space-y-3 px-4 py-4 text-sm text-fg-2">
        <p>
          Move the head of <span className="font-mono text-fg">{branch}</span> from <span className="font-mono text-fg">{shortHash(head)}</span> back to{" "}
          <span className="font-mono text-fg">{shortHash(target)}</span>. The workspace and databases are restored byte for byte.
        </p>
        <p className="tnum">
          {discarded.length} later checkpoint{discarded.length === 1 ? "" : "s"} leave the branch (they stay in the DAG and can be forked).
          {intents > 0 && <span className="text-staged"> {intents} staged HTTP intent{intents === 1 ? " is" : "s are"} discarded.</span>}
        </p>
        <p className="text-xs text-fg-3">The live project is not touched.</p>
      </div>
      <footer className="flex justify-end gap-2 border-t border-line px-4 py-3">
        <button type="button" className="ctl" onClick={closeDialog} data-autofocus>
          Cancel
        </button>
        <button type="button" className="ctl ctl-primary" onClick={() => void go()} disabled={busy}>
          <Undo2 {...ICON} />
          Roll back
        </button>
      </footer>
    </Modal>
  );
}
