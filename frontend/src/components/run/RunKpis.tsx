import type { RunSummary } from "../../api";
import { benchmarkLabel, fmtNum, fmtPct, tone } from "../../lib/format";
import { MIN_ANNUALISE_DAYS, tooShortToAnnualise } from "../../lib/metrics";
import { hasTraded, leader } from "../../lib/runs";
import { StatTile } from "../StatTile";

export function RunKpis({ run }: { run: RunSummary }) {
  const bench = run.benchmark?.total_return ?? null;
  // Agents that never traded still hold their starting cash; they are not "beating" anything.
  const ranked = run.agents.filter((a) => a.metrics.total_return !== null && hasTraded(a.metrics));
  const best = leader(run.agents);
  const idle = run.agents.length - run.agents.filter((a) => hasTraded(a.metrics)).length;
  const bestSharpe = ranked.reduce<(typeof ranked)[number] | undefined>(
    (top, a) => (a.metrics.sharpe !== null && (!top || a.metrics.sharpe > (top.metrics.sharpe ?? -Infinity)) ? a : top),
    undefined,
  );
  const beating = bench === null ? null : ranked.filter((a) => (a.metrics.total_return ?? 0) > bench).length;

  return (
    <div className="tiles">
      <StatTile
        label="Benchmark return"
        value={fmtPct(bench)}
        tone={tone(bench)}
        note={run.benchmark ? `${benchmarkLabel(run.benchmark_symbol)} · Sharpe ${fmtNum(run.benchmark.sharpe)}` : "No benchmark in this file"}
      />
      <StatTile
        label="Leading agent"
        value={fmtPct(best?.metrics.total_return)}
        tone={tone(best?.metrics.total_return)}
        note={best ? `${best.label} · Sharpe ${fmtNum(best.metrics.sharpe)}` : "no agent has traded yet"}
      />
      <StatTile
        label="Best Sharpe"
        value={fmtNum(bestSharpe?.metrics.sharpe)}
        note={
          tooShortToAnnualise(run.start_time, run.end_time)
            ? `Yearly figures (Sharpe, CAGR) appear once the run covers ${MIN_ANNUALISE_DAYS} days`
            : bestSharpe ? `${bestSharpe.label} · ${fmtPct(bestSharpe.metrics.total_return)}` : "—"
        }
      />
      <StatTile
        label="Beating the benchmark"
        value={beating === null ? "—" : `${beating} of ${ranked.length}`}
        note={beating === null ? "No benchmark to compare"
          : `agents that traded and returned more${idle ? ` (${idle} haven't traded)` : ""}`}
      />
    </div>
  );
}
