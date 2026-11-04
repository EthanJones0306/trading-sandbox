import type { RunSummary } from "../../api";
import { benchmarkLabel, fmtNum, fmtPct, tone } from "../../lib/format";
import { MIN_ANNUALISE_DAYS, tooShortToAnnualise } from "../../lib/metrics";
import { StatTile } from "../StatTile";

export function RunKpis({ run }: { run: RunSummary }) {
  const bench = run.benchmark?.total_return ?? null;
  const ranked = run.agents.filter((a) => a.metrics.total_return !== null);
  const best = ranked.reduce<(typeof ranked)[number] | undefined>(
    (top, a) => (!top || (a.metrics.total_return ?? -Infinity) > (top.metrics.total_return ?? -Infinity) ? a : top),
    undefined,
  );
  const bestSharpe = run.agents.reduce<(typeof run.agents)[number] | undefined>(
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
        label="Best agent return"
        value={fmtPct(best?.metrics.total_return)}
        tone={tone(best?.metrics.total_return)}
        note={best ? `${best.name} · Sharpe ${fmtNum(best.metrics.sharpe)}` : "—"}
      />
      <StatTile
        label="Best Sharpe"
        value={fmtNum(bestSharpe?.metrics.sharpe)}
        note={
          tooShortToAnnualise(run.start_time, run.end_time)
            ? `Yearly figures (Sharpe, CAGR) appear once the run covers ${MIN_ANNUALISE_DAYS} days`
            : bestSharpe ? `${bestSharpe.name} · ${fmtPct(bestSharpe.metrics.total_return)}` : "—"
        }
      />
      <StatTile
        label="Beating the benchmark"
        value={beating === null ? "—" : `${beating} of ${run.agents.length}`}
        note={beating === null ? "No benchmark to compare" : "agents with a higher total return"}
      />
    </div>
  );
}
