import { memo } from "react";
import {
  CartesianGrid, ReferenceLine, ResponsiveContainer, Scatter, ScatterChart, Tooltip, XAxis, YAxis, ZAxis,
} from "recharts";
import type { AgentSummary, Metrics } from "../../api";
import { fmtNum, fmtPct } from "../../lib/format";
import { seriesColor, type Selection } from "../../lib/selection";
import { AXIS, GRID } from "./chartTheme";
import { keyStyle } from "./keyStyle";

interface Point {
  x: number;
  y: number;
  name: string;
  sharpe: number | null;
  color: string;
  selected: boolean;
  benchmark: boolean;
}

interface Props {
  agents: AgentSummary[];
  benchmark: Metrics | null;
  selection: Selection;
}

const pctTick = (v: number) => fmtPct(v, { digits: 0, sign: false });

/** A dot with a transparent 24px hit area and a surface ring; the benchmark is a diamond. */
function Dot(props: { cx?: number; cy?: number; payload?: Point }) {
  const { cx, cy, payload } = props;
  if (cx === undefined || cy === undefined || !payload) return null;
  const ring = { stroke: "var(--surface-1)", strokeWidth: 2 };
  return (
    <g>
      <circle cx={cx} cy={cy} r={12} fill="transparent" />
      {payload.benchmark ? (
        <rect x={cx - 5} y={cy - 5} width={10} height={10} transform={`rotate(45 ${cx} ${cy})`} fill={payload.color} {...ring} />
      ) : (
        <circle cx={cx} cy={cy} r={payload.selected ? 5 : 4} fill={payload.color} {...ring} />
      )}
    </g>
  );
}

function ScatterTip({ active, payload }: { active?: boolean; payload?: { payload: Point }[] }) {
  const p = active ? payload?.[0]?.payload : undefined;
  if (!p) return null;
  return (
    <div className="tooltip" role="status">
      <div className="tooltip-title">{p.name}</div>
      <div className="tooltip-row"><span /><span className="tooltip-value">{fmtPct(p.y)}</span><span className="tooltip-name">return</span></div>
      <div className="tooltip-row"><span /><span className="tooltip-value">{fmtPct(p.x, { sign: false })}</span><span className="tooltip-name">volatility</span></div>
      <div className="tooltip-row"><span /><span className="tooltip-value">{fmtNum(p.sharpe)}</span><span className="tooltip-name">Sharpe</span></div>
    </div>
  );
}

/** Volatility (x) against total return (y). Agents on the charts are coloured (legend below); the rest stay muted. */
export const RiskReturnScatter = memo(function RiskReturnScatter({ agents, benchmark, selection }: Props) {
  const points: Point[] = [];
  for (const a of agents) {
    const { volatility: x, total_return: y, sharpe } = a.metrics;
    if (x === null || y === null) continue;
    const slot = selection.get(a.index);
    points.push({ x, y, sharpe, name: a.label, selected: slot !== undefined, benchmark: false,
      color: slot === undefined ? "var(--muted-mark)" : seriesColor(slot) });
  }
  // Muted dots first so coloured ones draw on top.
  points.sort((p, q) => Number(p.selected) - Number(q.selected));
  if (benchmark && benchmark.volatility !== null && benchmark.total_return !== null) {
    points.push({ x: benchmark.volatility, y: benchmark.total_return, sharpe: benchmark.sharpe, name: "Benchmark",
      color: "var(--benchmark)", selected: false, benchmark: true });
  }

  return (
    <div>
      <div className="chart" role="img" aria-label="Scatter of each agent's volatility against its total return">
      <ResponsiveContainer width="100%" height={300}>
        <ScatterChart margin={{ top: 12, right: 24, bottom: 4, left: 0 }}>
          <CartesianGrid {...GRID} vertical />
          <XAxis {...AXIS} type="number" dataKey="x" name="Volatility" tickFormatter={pctTick} domain={[0, "auto"]} />
          <YAxis {...AXIS} axisLine={false} type="number" dataKey="y" name="Return" width={52} tickFormatter={(v: number) => fmtPct(v, { digits: 0 })} />
          <ZAxis range={[64, 64]} />
          <ReferenceLine y={0} stroke="var(--baseline)" />
          <Tooltip cursor={false} isAnimationActive={false} content={<ScatterTip />} />
          <Scatter data={points} shape={<Dot />} isAnimationActive={false} />
        </ScatterChart>
      </ResponsiveContainer>
      </div>
      <div className="legend">
        {points.filter((p) => p.selected || p.benchmark).map((p) => (
          <span className="legend-item" key={p.name}>
            <span className={p.benchmark ? "swatch diamond" : "swatch dot"} style={keyStyle(p.color)} />
            {p.name}
          </span>
        ))}
        <span className="legend-item muted">
          <span className="swatch dot" style={keyStyle("var(--muted-mark)")} />
          other agents
        </span>
      </div>
    </div>
  );
});
