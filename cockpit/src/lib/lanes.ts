export function laneColor(name: string): string {
  return name === "main" ? "var(--text-secondary)" : "var(--semantic-branch)";
}
