import type { Tone } from "./graph";

export const TONE_COLOR: Record<Tone, string> = {
  committed: "var(--semantic-commit)",
  active: "var(--semantic-branch)",
  staged: "var(--semantic-staged)",
  blocked: "var(--accent-signal)",
  root: "var(--line-tick)",
};

export const TONE_LABEL: Record<Tone, string> = {
  committed: "committed",
  active: "uncommitted",
  staged: "staged HTTP intents",
  blocked: "critical alert",
  root: "root",
};
