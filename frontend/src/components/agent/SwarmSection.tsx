import { useMemo } from "react";
import type { AgentExtra } from "../../api";
import { CASH, foldShares, orderedKeys, OTHER, stepRows, withCash } from "../../lib/curves";
import { MAX_SERIES, seriesColor } from "../../lib/selection";
import { Card } from "../Card";
import { ShareAreaChart } from "../charts/ShareAreaChart";
import { SwarmDecisions } from "./Decisions";
import { SpecialistsTable } from "./SpecialistsTable";
import { UsageCard } from "./UsageCard";

/** A swarm's allocations over time, its specialists' records and, for an LLM allocator, its usage and decisions. */
export function SwarmSection({ extra, endTime, labels }: { extra: AgentExtra; endTime: number | null; labels: Record<string, string> }) {
  const allocations = extra.allocations ?? [];
  const reports = extra.reports ?? [];
  const chart = useMemo(() => {
    // Specialists get the categorical slots (folded to fit); idle capital is a neutral "Cash" band on top.
    const keys = orderedKeys(allocations.map((a) => a.allocation), reports.map((r) => r.name));
    const folded = foldShares(allocations, keys, MAX_SERIES);
    const series = folded.keys.map((k, i) => ({ key: k, name: labels[k] ?? k, color: k === OTHER ? "var(--muted-mark)" : seriesColor(i) }));
    const shares = withCash(folded.allocations);
    if (shares.some((a) => (a.allocation[CASH] ?? 0) > 0)) series.push({ key: CASH, name: CASH, color: "var(--neutral-fill)" });
    return { series, rows: stepRows(shares, series.map((s) => s.key), endTime) };
  }, [allocations, reports, endTime, labels]);

  const latest = allocations[allocations.length - 1]?.allocation ?? {};
  const allocator = extra.allocator;
  const usesLlm = typeof allocator?.api_calls === "number"; // an LLM allocator, whichever provider
  const every = extra.allocate_every_days;

  return (
    <>
      <Card
        id="allocations"
        title="Allocation to specialists"
        sub={`Share of the swarm's capital per specialist (the rest is cash), held until the next allocation${every ? ` (every ${every} days)` : ""}. Allocator: ${allocator?.label ?? "unknown"}.`}
      >
        {chart.rows.length ? (
          <ShareAreaChart rows={chart.rows} series={chart.series} label="Stacked allocation shares per specialist over time" hasEndRow={chart.rows.length > allocations.length} />
        ) : (
          <p className="muted">No allocations were recorded.</p>
        )}
      </Card>
      {reports.length > 0 && <SpecialistsTable reports={reports} shares={latest} labels={labels} />}
      {usesLlm && allocator && <UsageCard usage={allocator} title="LLM allocator usage" />}
      {usesLlm && <SwarmDecisions decisions={allocator?.decisions ?? []} labels={labels} />}
    </>
  );
}
