import type { AgentExtra } from "../../api";
import { fmtInt, fmtNum } from "../../lib/format";
import { Card } from "../Card";
import { fmtSetting, humanize } from "./values";

const ALLOCATOR_USAGE_KEYS = new Set([
  "label", "model", "effort", "api_calls", "cache_hits", "input_tokens", "output_tokens", "est_cost_usd",
  "served_by", "disabled", "issues", "decisions", "fallbacks", "by_provider",
]);

/** Rebalancing policy, risk overlays and swarm/LLM settings, when the agent reported any. */
export function SettingsCard({ extra }: { extra: AgentExtra }) {
  const { policy, overlays = [], allocator } = extra;
  const allocatorRows = allocator ? Object.entries(allocator).filter(([k]) => !ALLOCATOR_USAGE_KEYS.has(k)) : [];
  const swarmRows: [string, unknown][] = allocator
    ? [["allocator", allocator.label], ...allocatorRows, ["allocate_every_days", extra.allocate_every_days], ["max_specialist", extra.max_specialist]]
    : [];
  const llmRows: [string, unknown][] = extra.decide_every !== undefined
    ? [["decide_every", `${fmtInt(extra.decide_every)} bars`], ["anonymized", extra.anonymized]]
    : [];
  if (!policy && !overlays.length && !swarmRows.length && !llmRows.length) return null;

  return (
    <Card id="settings" title="Policy and risk overlays" sub="How the agent turns its targets into trades.">
      <div className="stack">
        {(policy || swarmRows.length > 0 || llmRows.length > 0) && (
          <dl className="kv">
            {policy && (
              <>
                <dt>Rebalance check</dt>
                <dd>every {fmtInt(policy.every)} bars</dd>
                <dt>Rebalances</dt>
                <dd>{fmtInt(policy.rebalances)}</dd>
                <dt>Max annual turnover</dt>
                <dd>{policy.max_annual_turnover === null ? "no limit" : `${fmtNum(policy.max_annual_turnover, 1)}× equity a year`}</dd>
                <dt>Skipped for turnover</dt>
                <dd>{fmtInt(policy.skipped_for_turnover)}</dd>
              </>
            )}
            {[...swarmRows, ...llmRows].map(([k, v]) => (
              <Row key={k} label={humanize(k)} value={fmtSetting(k, v)} />
            ))}
          </dl>
        )}
        {overlays.length > 0 ? (
          overlays.map((o, i) => (
            <div className="overlay" key={`${o.type}-${i}`}>
              <h3>{o.type}</h3>
              <dl className="kv" style={{ marginTop: 8 }}>
                {Object.entries(o).filter(([k]) => k !== "type").map(([k, v]) => (
                  <Row key={k} label={humanize(k)} value={fmtSetting(k, v)} />
                ))}
              </dl>
            </div>
          ))
        ) : (
          <p className="muted">No risk overlays.</p>
        )}
      </div>
    </Card>
  );
}

function Row({ label, value }: { label: string; value: string }) {
  return (
    <>
      <dt>{label}</dt>
      <dd>{value}</dd>
    </>
  );
}
