import { memo, useMemo } from "react";
import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { ChartRow } from "../../lib/curves";
import { axisDateFormat, fmtDate, fmtPct } from "../../lib/format";
import { niceTicks, valueRange } from "../../lib/ticks";
import { AXIS, CURSOR, GRID, MARGIN } from "./chartTheme";
import { ChartTooltip, type TooltipSeries } from "./ChartTooltip";

interface Props {
  rows: ChartRow[];
  series: TooltipSeries[];
  height: number;
  /** Accessible description of what the chart shows. */
  label: string;
  /** Charts with the same id share a crosshair. */
  syncId?: string;
  /** Drawdown charts sit below zero, so their axis tops out at 0%. */
  variant?: "returns" | "drawdown";
}

const pctTick = (v: number) => fmtPct(v, { digits: 0, sign: v !== 0 });

/** Lines of fractions over time (% return or drawdown), with a crosshair readout of every series. */
export const TimeSeriesChart = memo(function TimeSeriesChart({ rows, series, height, label, syncId, variant = "returns" }: Props) {
  const ticks = useMemo(() => {
    const [lo, hi] = valueRange(rows, series.map((s) => s.key));
    return niceTicks(lo, variant === "drawdown" ? 0 : hi);
  }, [rows, series, variant]);
  return (
    <div className="chart" role="img" aria-label={label}>
      <ResponsiveContainer width="100%" height={height}>
        <LineChart data={rows} margin={MARGIN} syncId={syncId}>
          <CartesianGrid {...GRID} />
          <XAxis
            {...AXIS}
            dataKey="t"
            type="number"
            scale="time"
            domain={["dataMin", "dataMax"]}
            tickFormatter={axisDateFormat(rows[0]?.t ?? 0, rows[rows.length - 1]?.t ?? 0)}
            minTickGap={48}
          />
          <YAxis
            {...AXIS}
            axisLine={false}
            width={52}
            tickFormatter={pctTick}
            ticks={ticks}
            domain={[ticks[0] ?? 0, ticks[ticks.length - 1] ?? 0]}
          />
          <ReferenceLine y={0} stroke="var(--baseline)" strokeWidth={1} />
          <Tooltip
            cursor={CURSOR}
            isAnimationActive={false}
            content={<ChartTooltip series={series} title={fmtDate} format={(v) => fmtPct(v)} byValue />}
          />
          {series.map((s) => (
            <Line
              key={s.key}
              dataKey={s.key}
              name={s.name}
              stroke={s.color}
              strokeWidth={s.dashed ? 1.5 : 2}
              strokeDasharray={s.dashed ? "5 4" : undefined}
              strokeLinecap="round"
              strokeLinejoin="round"
              dot={false}
              activeDot={{ r: 4, strokeWidth: 2, stroke: "var(--surface-1)", fill: s.color }}
              isAnimationActive={false}
              connectNulls
            />
          ))}
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
});
