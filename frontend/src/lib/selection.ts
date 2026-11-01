// Which agents are drawn on the run charts, and which colour slot each one wears.
//
// The categorical palette has 8 validated slots, so at most 8 agents are drawn at once.
// A slot belongs to an agent for as long as it stays selected: changing the selection never
// repaints the agents that remain (colour follows the entity, not its rank).

export const MAX_SERIES = 8;

/** agent index -> colour slot (0-based), in selection order. */
export type Selection = ReadonlyMap<number, number>;

/** Keep the slots of agents still wanted, give new ones the lowest free slots, cap at MAX_SERIES. */
export function select(prev: Selection, wanted: readonly number[]): Map<number, number> {
  const next = new Map<number, number>();
  const unique = [...new Set(wanted)];
  for (const index of unique) {
    const slot = prev.get(index);
    if (slot !== undefined) next.set(index, slot);
  }
  const used = new Set(next.values());
  for (const index of unique) {
    if (next.has(index)) continue;
    if (next.size >= MAX_SERIES) break;
    let slot = 0;
    while (used.has(slot)) slot++;
    used.add(slot);
    next.set(index, slot);
  }
  return next;
}

/** Add or remove one agent. Adding beyond MAX_SERIES leaves the selection unchanged. */
export function toggle(prev: Selection, index: number): Map<number, number> {
  if (prev.has(index)) return select(prev, [...prev.keys()].filter((i) => i !== index));
  if (prev.size >= MAX_SERIES) return new Map(prev);
  return select(prev, [...prev.keys(), index]);
}

/** CSS colour for a slot; the values live in the theme tokens, so charts re-theme without re-rendering. */
export const seriesColor = (slot: number) => `var(--series-${slot + 1})`;
