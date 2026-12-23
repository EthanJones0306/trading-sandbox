import type { AgentSummary } from "../../api";
import { fmtInt, fmtMoney, fmtPct, tone } from "../../lib/format";
import { seriesColor, type Selection } from "../../lib/selection";
import { keyStyle } from "./keyStyle";

interface Props {
  agents: AgentSummary[];
  startingCash: number | null;
  selection: Selection;
}

/** Fees as a share of starting cash, largest first, beside each agent's return and trade count. */
export function FeeBars({ agents, startingCash, selection }: Props) {
  const rows = agents
    .filter((a) => (a.metrics.total_fees ?? 0) > 0)
    .sort((a, b) => (b.metrics.total_fees ?? 0) - (a.metrics.total_fees ?? 0));
  const max = Math.max(...rows.map((a) => a.metrics.total_fees ?? 0), 0);
  if (!rows.length || max === 0) return <p className="muted">No fees were paid in this run.</p>;

  return (
    <ul className="bars">
      {rows.map((a) => {
        const fees = a.metrics.total_fees ?? 0;
        const slot = selection.get(a.index);
        const share = startingCash ? fees / startingCash : null;
        return (
          <li className="bar-row" key={a.index}>
            <div className="bar-head">
              <span className="bar-name" title={a.name}>{a.label}</span>
              <span className="bar-figures num">
                {fmtMoney(fees)}
                {share !== null && <span className="muted"> ({fmtPct(share, { sign: false })})</span>}
                {" · "}
                <span className={tone(a.metrics.total_return)}>{fmtPct(a.metrics.total_return)}</span>
                <span className="muted"> · {fmtInt(a.metrics.n_trades)} trades</span>
              </span>
            </div>
            <div className="bar-track" aria-hidden="true">
              <div
                className="bar-fill"
                style={{ width: `${(fees / max) * 100}%`, ...(slot === undefined ? {} : keyStyle(seriesColor(slot))) }}
              />
            </div>
          </li>
        );
      })}
    </ul>
  );
}
