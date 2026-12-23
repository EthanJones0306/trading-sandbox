import { useMemo, useState } from "react";
import type { AgentSummary, RunSummary } from "../../api";
import { makeGrid, resample, timeExtent, toDrawdowns, toReturns, toRows, type ChartRow } from "../../lib/curves";
import { MAX_SERIES, select, seriesColor, toggle, type Selection } from "../../lib/selection";
import { hasTraded } from "../../lib/runs";
import { sortBy } from "../../lib/sort";
import { Card } from "../Card";
import type { TooltipSeries } from "../charts/ChartTooltip";
import { FeeBars } from "../charts/FeeBars";
import { RiskReturnScatter } from "../charts/RiskReturnScatter";
import { SeriesPicker, type Group } from "../charts/SeriesPicker";
import { TimeSeriesChart } from "../charts/TimeSeriesChart";

const GRID_POINTS = 800; // about one point per pixel of a wide chart
const BENCH = "bench";
const keyOf = (index: number) => `a${index}`;

interface Prepared {
  grid: number[];
  returns: Map<string, (number | null)[]>;
  drawdowns: Map<string, (number | null)[]>;
}

/** Every curve on one shared time grid, once per run: returns hold the last value, drawdowns keep troughs. */
function prepare(run: RunSummary): Prepared {
  const curves = new Map(run.agents.map((a) => [keyOf(a.index), a.equity_curve]));
  if (run.benchmark_curve?.length) curves.set(BENCH, run.benchmark_curve);
  const extent = timeExtent([...curves.values()]);
  const grid = extent ? makeGrid(extent[0], extent[1], GRID_POINTS) : [];
  const returns = new Map<string, (number | null)[]>();
  const drawdowns = new Map<string, (number | null)[]>();
  for (const [key, curve] of curves) {
    returns.set(key, resample(toReturns(curve), grid, "last"));
    drawdowns.set(key, resample(toDrawdowns(curve), grid, "min"));
  }
  return { grid, returns, drawdowns };
}

function rowsFor(p: Prepared, from: Prepared["returns"], keys: string[]): ChartRow[] {
  return toRows(p.grid, keys.map((key) => ({ key, values: from.get(key) ?? [] })));
}

export function RunCharts({ run }: { run: RunSummary }) {
  const ranked = useMemo(() => sortBy(run.agents, (a) => a.metrics.total_return, "desc"), [run]);
  // "Top 5" means the five best agents that have actually traded; an idle agent's flat line says nothing.
  const top5 = useMemo(() => {
    const active = ranked.filter((a) => hasTraded(a.metrics));
    return (active.length ? active : ranked).slice(0, 5);
  }, [ranked]);
  const [selection, setSelection] = useState<Selection>(() => select(new Map(), top5.map((a) => a.index)));
  const hasBenchmark = Boolean(run.benchmark_curve?.length);
  const [showBenchmark, setShowBenchmark] = useState(true);

  const prepared = useMemo(() => prepare(run), [run]);

  const series = useMemo<TooltipSeries[]>(() => {
    const out: TooltipSeries[] = ranked
      .filter((a) => selection.has(a.index))
      .map((a) => ({ key: keyOf(a.index), name: a.label, color: seriesColor(selection.get(a.index) ?? 0) }));
    if (hasBenchmark && showBenchmark) out.push({ key: BENCH, name: "Benchmark", color: "var(--benchmark)", dashed: true });
    return out;
  }, [ranked, selection, hasBenchmark, showBenchmark]);

  const keys = useMemo(() => series.map((s) => s.key), [series]);
  const returnRows = useMemo(() => rowsFor(prepared, prepared.returns, keys), [prepared, keys]);
  const drawdownRows = useMemo(() => rowsFor(prepared, prepared.drawdowns, keys), [prepared, keys]);

  const onGroup = (group: Group) => {
    const pick: AgentSummary[] = group === "top" ? top5 : ranked.filter((a) => a.kind === group);
    setSelection((prev) => select(prev, pick.slice(0, MAX_SERIES).map((a) => a.index)));
  };

  const empty = series.length === 0;
  return (
    <>
      <Card
        id="equity"
        title="Return since start"
        sub={`Equity of each agent as a % change from its starting value${hasBenchmark ? "; the dashed line is the benchmark" : ""}. Times are UTC.`}
      >
        <div className="stack">
          <SeriesPicker
            agents={ranked}
            selection={selection}
            showBenchmark={showBenchmark}
            hasBenchmark={hasBenchmark}
            onToggle={(i) => setSelection((prev) => toggle(prev, i))}
            onGroup={onGroup}
            onClear={() => setSelection(new Map())}
            onToggleBenchmark={() => setShowBenchmark((v) => !v)}
          />
          {empty ? (
            <p className="muted">Pick at least one agent above to draw its curve.</p>
          ) : (
            <TimeSeriesChart rows={returnRows} series={series} height={340} syncId="run" label="Return since start for the selected agents" />
          )}
          {!hasBenchmark && <p className="chart-note">This results file has no benchmark curve (it predates them).</p>}
        </div>
      </Card>

      <Card id="drawdown" title="Drawdown" sub="Distance below each agent's running peak, for the agents selected above.">
        {empty ? (
          <p className="muted">No agents selected.</p>
        ) : (
          <TimeSeriesChart rows={drawdownRows} series={series} height={220} syncId="run" variant="drawdown" label="Drawdown from peak for the selected agents" />
        )}
      </Card>

      <div className="grid-2">
        <Card id="risk-return" title="Risk vs return" sub="Annualised volatility against total return. Selected agents are coloured and labelled; ◆ is the benchmark.">
          <RiskReturnScatter agents={run.agents} benchmark={run.benchmark} selection={selection} />
        </Card>
        <Card id="fees" title="Fees vs return" sub="Total fees paid (share of starting cash), with each agent's return and trade count. Agents that paid no fees are left out.">
          <FeeBars agents={run.agents} startingCash={run.starting_cash} selection={selection} />
        </Card>
      </div>
    </>
  );
}
