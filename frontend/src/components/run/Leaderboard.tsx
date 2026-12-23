import { ArrowDown, ArrowUp, ArrowUpDown } from "lucide-react";
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import type { AgentSummary, MetricKey, Metrics, RunSummary } from "../../api";
import { tone, benchmarkLabel } from "../../lib/format";
import { METRIC_COLUMNS } from "../../lib/metrics";
import { hasTraded } from "../../lib/runs";
import { sortBy, type SortDir } from "../../lib/sort";
import { IssueBadge, KindBadge } from "../Badges";
import { Card } from "../Card";

type Row = { agent: AgentSummary | null; metrics: Metrics };

export function Leaderboard({ run }: { run: RunSummary }) {
  const [sort, setSort] = useState<{ key: MetricKey; dir: SortDir }>({ key: "total_return", dir: "desc" });
  const [allColumns, setAllColumns] = useState(false);
  const columns = allColumns ? METRIC_COLUMNS : METRIC_COLUMNS.filter((c) => c.core);
  // The kind tag only helps when a run mixes strategies, swarms and LLM agents.
  const mixedKinds = new Set(run.agents.map((a) => a.kind)).size > 1;
  const idle = run.agents.filter((a) => !hasTraded(a.metrics)).length;

  const rows = useMemo(() => {
    const all: Row[] = run.agents.map((a) => ({ agent: a, metrics: a.metrics }));
    if (run.benchmark) all.push({ agent: null, metrics: run.benchmark });
    // Agents that haven't traded go last (unranked) so they don't split the real ranking.
    const sorted = sortBy(all, (r) => r.metrics[sort.key], sort.dir);
    return [...sorted.filter((r) => !r.agent || hasTraded(r.metrics)), ...sorted.filter((r) => r.agent && !hasTraded(r.metrics))];
  }, [run, sort]);

  const onSort = (key: MetricKey) => {
    const col = METRIC_COLUMNS.find((c) => c.key === key);
    setSort((s) => (s.key === key ? { key, dir: s.dir === "asc" ? "desc" : "asc" } : { key, dir: col?.bestFirst ?? "desc" }));
  };

  let rank = 0;
  return (
    <Card
      id="leaderboard"
      title="Leaderboard"
      sub={`Click a column to sort; click an agent for its trades and reasoning. The benchmark (${benchmarkLabel(run.benchmark_symbol).toLowerCase()}) sits where it ranks.${idle ? ` Agents that haven't traded yet are listed last, greyed out.` : ""}`}
      actions={
        <button type="button" className="btn" aria-pressed={allColumns} onClick={() => setAllColumns((v) => !v)}>
          {allColumns ? "Fewer columns" : `All columns (${METRIC_COLUMNS.length})`}
        </button>
      }
      flush
    >
      <div className="table-scroll" tabIndex={0} role="region" aria-labelledby="leaderboard-title">
        <table>
          <thead>
            <tr>
              <th scope="col" className="left sticky-col">Agent</th>
              {columns.map((c) => {
                const active = sort.key === c.key;
                const Icon = !active ? ArrowUpDown : sort.dir === "asc" ? ArrowUp : ArrowDown;
                return (
                  <th key={c.key} scope="col" aria-sort={active ? (sort.dir === "asc" ? "ascending" : "descending") : undefined}>
                    <button type="button" className="sort-btn" onClick={() => onSort(c.key)} title={c.help}>
                      {c.label}
                      <Icon size={12} aria-hidden="true" />
                    </button>
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {rows.map(({ agent, metrics }) => {
              if (!agent) {
                return (
                  <tr key="benchmark" className="bench-row">
                    <th scope="row" className="left sticky-col">
                      <div className="agent-cell"><span className="rank" aria-hidden="true" />Benchmark</div>
                    </th>
                    {columns.map((c) => <td key={c.key} className="num">{c.format(metrics)}</td>)}
                  </tr>
                );
              }
              const flagged = agent.n_errors > 0 || agent.n_rejections > 0;
              const traded = hasTraded(agent.metrics);
              if (traded) rank += 1;
              const cls = [flagged ? "flagged" : "", traded ? "" : "idle"].filter(Boolean).join(" ");
              return (
                <tr key={agent.index} className={cls || undefined}>
                  <th scope="row" className="left sticky-col" style={{ fontWeight: "inherit" }}>
                    <div className="agent-cell">
                      <span className="rank num">{traded ? rank : ""}</span>
                      <Link to={`agents/${agent.index}`} title={agent.name}>{agent.label}</Link>
                      {mixedKinds && <KindBadge kind={agent.kind} />}
                      {!traded && <span className="badge badge-idle">No trades</span>}
                      <IssueBadge errors={agent.n_errors} rejections={agent.n_rejections} />
                    </div>
                  </th>
                  {columns.map((c) => (
                    <td key={c.key} className={`num${c.signed ? ` ${tone(metrics[c.key])}` : ""}`}>{c.format(metrics)}</td>
                  ))}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </Card>
  );
}
