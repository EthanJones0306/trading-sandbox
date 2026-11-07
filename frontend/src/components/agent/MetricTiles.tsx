import type { Metrics } from "../../api";
import { fmtDrawdown, fmtInt, fmtMoney, fmtNum, fmtPct, fmtPts, tone } from "../../lib/format";
import { StatTile } from "../StatTile";

export function MetricTiles({ metrics: m, benchmark, fundingPaid }: {
  metrics: Metrics;
  benchmark: Metrics | null;
  /** Net perpetual-futures funding paid (negative = received), for runs with funding data. */
  fundingPaid?: number | null;
}) {
  const excess = m.total_return !== null && benchmark?.total_return != null ? m.total_return - benchmark.total_return : null;
  return (
    <div className="tiles compact">
      <StatTile
        label="Total return"
        value={fmtPct(m.total_return)}
        tone={tone(m.total_return)}
        note={excess === null ? undefined : <><span className={tone(excess)}>{fmtPts(excess)}</span> vs benchmark</>}
      />
      <StatTile label="CAGR" value={fmtPct(m.cagr)} tone={tone(m.cagr)} />
      <StatTile label="Sharpe" value={fmtNum(m.sharpe)} note={`Sortino ${fmtNum(m.sortino)}`} />
      <StatTile label="Max drawdown" value={fmtDrawdown(m.max_drawdown)} note={`Calmar ${fmtNum(m.calmar)}`} />
      <StatTile label="Volatility" value={fmtPct(m.volatility, { sign: false })} note="annualised" />
      <StatTile label="Win rate" value={fmtPct(m.win_rate, { sign: false })} note={`${fmtInt(m.n_round_trips)} round trips`} />
      <StatTile label="Exposure" value={fmtPct(m.exposure, { sign: false })} note="average invested" />
      <StatTile label="Trades" value={fmtInt(m.n_trades)} note={`${fmtMoney(m.total_fees)} fees`} />
      {typeof fundingPaid === "number" && fundingPaid !== 0 && (
        <StatTile
          label={fundingPaid > 0 ? "Funding paid" : "Funding received"}
          value={fmtMoney(Math.abs(fundingPaid))}
          tone={fundingPaid > 0 ? "down" : "up"}
          note="perpetual futures, over the run"
        />
      )}
      <StatTile label="Final equity" value={fmtMoney(m.final_equity)} />
    </div>
  );
}
