import { memo, useState } from "react";
import { Area, AreaChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { ChartRow } from "../../lib/curves";
import { axisDateFormat, fmtDate, fmtDateTime, fmtPct } from "../../lib/format";
import { AXIS, CURSOR, GRID, MARGIN } from "./chartTheme";
import { ChartTooltip, type TooltipSeries } from "./ChartTooltip";
import { keyStyle } from "./keyStyle";

interface Props {
  rows: ChartRow[];
  series: TooltipSeries[];
  label: string;
  /** The last row only extends the final step to the run's end; the table leaves it out. */
  hasEndRow?: boolean;
}

/** Stacked, step-shaped shares over time (held until the next change), with a table view. */
export const ShareAreaChart = memo(function ShareAreaChart({ rows, series, label, hasEndRow }: Props) {
  const [table, setTable] = useState(false);
  const tableRows = hasEndRow ? rows.slice(0, -1) : rows;
  return (
    <div>
      <div className="chart" role="img" aria-label={label}>
        <ResponsiveContainer width="100%" height={260}>
          <AreaChart data={rows} margin={MARGIN}>
            <CartesianGrid {...GRID} />
            <XAxis {...AXIS} dataKey="t" type="number" scale="time" domain={["dataMin", "dataMax"]} tickFormatter={axisDateFormat(rows[0]?.t ?? 0, rows[rows.length - 1]?.t ?? 0)} minTickGap={48} />
            <YAxis {...AXIS} axisLine={false} width={44} domain={[0, 1]} ticks={[0, 0.25, 0.5, 0.75, 1]} tickFormatter={(v: number) => fmtPct(v, { digits: 0, sign: false })} />
            <Tooltip
              cursor={CURSOR}
              isAnimationActive={false}
              content={<ChartTooltip series={series} title={fmtDateTime} format={(v) => fmtPct(v, { sign: false })} />}
            />
            {series.map((s) => (
              <Area
                key={s.key}
                dataKey={s.key}
                name={s.name}
                type="stepAfter"
                stackId="shares"
                fill={s.color}
                fillOpacity={0.88}
                stroke="var(--surface-1)"
                strokeWidth={2}
                isAnimationActive={false}
                activeDot={false}
              />
            ))}
          </AreaChart>
        </ResponsiveContainer>
      </div>
      <div className="legend">
        {series.map((s) => (
          <span className="legend-item" key={s.key}>
            <span className="swatch" style={keyStyle(s.color)} />
            {s.name}
          </span>
        ))}
      </div>
      <details className="chart-note" open={table} onToggle={(e) => setTable(e.currentTarget.open)}>
        <summary>Table view</summary>
        {table && (
          <div className="table-scroll" tabIndex={0} role="region" aria-label={`${label} (table)`} style={{ maxHeight: 320 }}>
            <table className="mini-table">
              <thead>
                <tr>
                  <th className="left" scope="col">From</th>
                  {series.map((s) => <th key={s.key} scope="col">{s.name}</th>)}
                </tr>
              </thead>
              <tbody>
                {tableRows.map((r) => (
                  <tr key={r.t}>
                    <td className="left num">{fmtDate(r.t)}</td>
                    {series.map((s) => <td key={s.key} className="num">{fmtPct(r[s.key], { sign: false })}</td>)}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </details>
    </div>
  );
});
