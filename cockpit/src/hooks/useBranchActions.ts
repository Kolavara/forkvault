import { lineage } from "../lib/graph";
import { recover } from "../state/controller";
import { useStepIndex } from "../state/derived";
import { openDialog, useCockpit } from "../state/store";

export function useBranchActions() {
  const dag = useCockpit((s) => s.dag);
  const status = useCockpit((s) => s.status);
  const target = useCockpit((s) => s.targetBranch);
  const selection = useCockpit((s) => s.selection);
  const { partialBranches } = useStepIndex();
  const branch = status?.branches.find((b) => b.name === target) ?? null;
  const selectedNode = selection?.kind === "node" ? selection.id : null;
  const onLineage = dag && branch ? lineage(dag, branch.head) : new Set<string>();
  const writable = branch !== null && (branch.status === "active" || branch.status === "awaiting_approval");
  return {
    branch,
    selectedNode,
    canFork: branch !== null || selectedNode !== null,
    canRollback: writable && selectedNode !== null && selectedNode !== branch.head && onLineage.has(selectedNode),
    canCommit: writable && dag !== null && branch.head !== dag.baseline,
    needsRecover: branch !== null && partialBranches.has(branch.name),
    fork: () => openDialog({ kind: "fork", from: selectedNode ?? branch?.name ?? "main" }),
    rollback: () => branch && selectedNode && openDialog({ kind: "rollback", branch: branch.name, target: selectedNode }),
    commit: () => branch && openDialog({ kind: "commit", branch: branch.name }),
    recover: () => branch && void recover(branch.name),
  };
}
