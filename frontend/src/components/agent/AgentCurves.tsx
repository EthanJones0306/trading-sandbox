import { useMemo } from "react";
import type { Curve } from "../../api";
import { makeGrid, resample, timeExtent, toDrawdowns, toReturns, toRows } from "../../lib/curves";
import { Card } from "../Card";
import type { TooltipSeries } from "../charts/ChartTooltip";
import { keyStyle } from "../charts/keyStyle";
import { TimeSeriesChart } from "../charts/TimeSeriesChart";

const GRID_POINTS = 1600;

/** The agent's return and drawdown at detail resolution, against the benchmark when the file has one. */
export function AgentCurves({ name, curve, benchmark }: { name: string; curve: Curve; benchmark: Curve | null }) {
  const { series, returns, drawdowns } = useMemo(() => {
    const curves: [string, Curve][] = [["agent", curve]];
    if (benchmark?.length) curves.push(["bench", benchmark]);
    const extent = timeExtent(curves.map(([, c]) => c));
    const grid = extent ? makeGrid(extent[0], extent[1], GRID_POINTS) : [];
    const build = (fn: (c: Curve) => Curve, mode: "last" | "min") =>
      toRows(grid, curves.map(([key, c]) => ({ key, values: resample(fn(c), grid, mode) })));
    const series: TooltipSeries[] = [{ key: "agent", name, color: "var(--series-1)" }];
    if (benchmark?.length) series.push({ key: "bench", name: "Benchmark", color: "var(--benchmark)", dashed: true });
    return { series, returns: build(toReturns, "last"), drawdowns: build(toDrawdowns, "min") };
  }, [name, curve, benchmark]);

  if (!curve.length) {
    return <Card title="Equity"><p className="muted">This agent has no equity curve.</p></Card>;
  }
  return (
    <Card id="curves" title="Return and drawdown" sub="Detail resolution. Times are UTC.">
      <div className="stack">
        <div className="legend" style={{ marginTop: 0 }}>
          {series.map((s) => (
            <span className="legend-item" key={s.key}>
              <span className={`line-key${s.dashed ? " dashed" : ""}`} style={keyStyle(s.color)} />
              {s.name}
            </span>
          ))}
        </div>
        <TimeSeriesChart rows={returns} series={series} height={300} syncId="agent" label={`Return since start for ${name}`} />
        <div>
          <div className="eyebrow">Drawdown from peak</div>
          <TimeSeriesChart rows={drawdowns} series={series} height={180} syncId="agent" variant="drawdown" label={`Drawdown from peak for ${name}`} />
        </div>
      </div>
    </Card>
  );
}
