import { useMemo } from "react";
import type { AgentExtra } from "../../api";
import { CASH, orderedKeys, stepRows, withCash } from "../../lib/curves";
import { seriesColor } from "../../lib/selection";
import { Card } from "../Card";
import { ShareAreaChart } from "../charts/ShareAreaChart";
import { LlmDecisions } from "./Decisions";
import { UsageCard } from "./UsageCard";

/** An LLM agent's usage, the target weights it chose over time, and its decision log. */
export function LlmSection({ extra, symbols, endTime }: { extra: AgentExtra; symbols: string[]; endTime: number | null }) {
  const decisions = extra.decisions ?? [];
  const chart = useMemo(() => {
    const allocations = withCash(decisions.map((d) => ({ time: d.time, allocation: d.after_risk_limits ?? d.weights })));
    const keys = orderedKeys(allocations.map((a) => a.allocation), [...symbols, CASH]);
    const assets = keys.filter((k) => k !== CASH);
    const ordered = keys.includes(CASH) ? [...assets, CASH] : assets;
    const series = ordered.map((k, i) => ({ key: k, name: k, color: k === CASH ? "var(--neutral-fill)" : seriesColor(i) }));
    return { series, rows: stepRows(allocations, ordered, endTime), count: allocations.length };
  }, [decisions, symbols, endTime]);

  return (
    <>
      <UsageCard usage={extra} />
      {chart.count > 0 && (
        <Card id="weights" title="Target weights" sub="The weights the model chose (after risk limits), held until its next decision.">
          <ShareAreaChart rows={chart.rows} series={chart.series} label="Stacked target weights per asset over time" hasEndRow={chart.rows.length > chart.count} />
        </Card>
      )}
      <LlmDecisions decisions={decisions} />
    </>
  );
}
