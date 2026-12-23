import type { AgentKind, AgentSummary } from "../../api";
import { MAX_SERIES, seriesColor, type Selection } from "../../lib/selection";
import { keyStyle } from "./keyStyle";

export type Group = "top" | AgentKind;

const GROUP_LABEL: Record<Group, string> = { top: "Top 5", strategy: "Strategies", swarm: "Swarms", llm: "LLM agents" };

interface Props {
  /** Agents in leaderboard order (best return first). */
  agents: AgentSummary[];
  selection: Selection;
  showBenchmark: boolean;
  hasBenchmark: boolean;
  onToggle: (index: number) => void;
  onGroup: (group: Group) => void;
  onClear: () => void;
  onToggleBenchmark: () => void;
}

/** Quick groups plus one toggle chip per agent; the chips are the charts' legend. */
export function SeriesPicker(props: Props) {
  const { agents, selection, showBenchmark, hasBenchmark } = props;
  const kinds = (["strategy", "swarm", "llm"] as const).filter((k) => agents.some((a) => a.kind === k));
  const groups: Group[] = ["top", ...(kinds.length > 1 ? kinds : [])];
  const full = selection.size >= MAX_SERIES;

  return (
    <div className="chart-controls">
      <div className="control-row" role="group" aria-label="Quick selections">
        <span className="control-label">Show</span>
        {groups.map((g) => (
          <button key={g} type="button" className="btn" onClick={() => props.onGroup(g)}>
            {GROUP_LABEL[g]}
          </button>
        ))}
        <button type="button" className="btn btn-ghost" onClick={props.onClear} disabled={selection.size === 0}>
          Clear
        </button>
        <span className="control-label" aria-live="polite">
          {selection.size} of {agents.length} shown{full ? ` (max ${MAX_SERIES})` : ""}
        </span>
      </div>
      <div className="chip-row" role="group" aria-label="Series on the charts">
        {hasBenchmark && (
          <button type="button" className="chip" aria-pressed={showBenchmark} onClick={props.onToggleBenchmark}>
            <span className="line-key dashed" style={keyStyle(showBenchmark ? "var(--benchmark)" : "var(--muted-mark)")} />
            <span className="chip-label">Benchmark</span>
          </button>
        )}
        {agents.map((a) => {
          const slot = selection.get(a.index);
          const on = slot !== undefined;
          return (
            <button
              key={a.index}
              type="button"
              className="chip"
              aria-pressed={on}
              disabled={!on && full}
              title={!on && full ? `Up to ${MAX_SERIES} agents at once; hide one first` : a.name}
              onClick={() => props.onToggle(a.index)}
            >
              <span className="line-key" style={keyStyle(on ? seriesColor(slot) : "var(--muted-mark)")} />
              <span className="chip-label">{a.label}</span>
            </button>
          );
        })}
      </div>
    </div>
  );
}
