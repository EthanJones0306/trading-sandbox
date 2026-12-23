/** Whose research to show: the free model the live news traders use, or the Claude trial (docs/claude-trial.md). */
export type Analyst = "free" | "claude";

export const ANALYSTS: readonly { key: Analyst; label: string }[] = [
  { key: "free", label: "Free model" },
  { key: "claude", label: "Claude" },
];

/** The analyst named in the page address (?analyst=claude); anything else means the free model. */
export function analystFrom(param: string | null): Analyst {
  return param === "claude" ? "claude" : "free";
}
