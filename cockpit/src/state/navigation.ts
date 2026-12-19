import { stage } from "./stage";
import { select } from "./store";

/** Select a checkpoint and bring it into view in whichever stage engine is mounted. */
export function jumpTo(id: string): void {
  select(id.startsWith("attempt:") ? { kind: "attempt", id } : { kind: "node", id });
  stage().focus(id);
}
