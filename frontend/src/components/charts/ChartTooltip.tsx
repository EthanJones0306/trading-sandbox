import type { TooltipProps } from "recharts";
import { keyStyle } from "./keyStyle";

export interface TooltipSeries {
  key: string;
  name: string;
  color: string;
  dashed?: boolean;
}

interface Props extends TooltipProps<number, string> {
  series: TooltipSeries[];
  title: (label: number) => string;
  format: (value: number) => string;
  /** Order rows by value, highest first (multi-line charts) instead of series order. */
  byValue?: boolean;
}

/** One readout for every series at the hovered time: value first (strong), then the name. */
export function ChartTooltip({ active, payload, label, series, title, format, byValue }: Props) {
  if (!active || !payload?.length || typeof label !== "number") return null;
  const row = payload[0]?.payload as Record<string, number | null> | undefined;
  if (!row) return null;
  const rows = series
    .map((s) => ({ ...s, value: row[s.key] }))
    .filter((s): s is TooltipSeries & { value: number } => typeof s.value === "number");
  if (byValue) rows.sort((a, b) => b.value - a.value);
  return (
    <div className="tooltip" role="status">
      <div className="tooltip-title">{title(label)}</div>
      {rows.map((s) => (
        <div className="tooltip-row" key={s.key}>
          <span className={`line-key${s.dashed ? " dashed" : ""}`} style={keyStyle(s.color)} />
          <span className="tooltip-value">{format(s.value)}</span>
          <span className="tooltip-name">{s.name}</span>
        </div>
      ))}
    </div>
  );
}
