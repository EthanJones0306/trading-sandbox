import type { SpecialistReport, Weights } from "../../api";
import { fmtDrawdown, fmtInt, fmtNum, fmtPct, tone } from "../../lib/format";
import { sortBy } from "../../lib/sort";
import { Card } from "../Card";

/** Each specialist's latest track record, as the allocator last saw it, beside its current share. */
export function SpecialistsTable({ reports, shares, labels }: { reports: SpecialistReport[]; shares: Weights; labels: Record<string, string> }) {
  const rows = sortBy(reports, (r) => shares[r.name] ?? 0, "desc");
  return (
    <Card id="specialists" title="Specialists" sub="Latest record of each specialist (at the last allocation)." flush>
      <div className="table-scroll" tabIndex={0} role="region" aria-labelledby="specialists-title">
        <table>
          <thead>
            <tr>
              <th scope="col" className="left">Specialist</th>
              <th scope="col">Share</th>
              <th scope="col">7d</th>
              <th scope="col">30d</th>
              <th scope="col">90d</th>
              <th scope="col">Vol 30d</th>
              <th scope="col">Sharpe 30d</th>
              <th scope="col">Drawdown</th>
              <th scope="col">Max DD</th>
              <th scope="col">Turnover 30d</th>
              <th scope="col">Days live</th>
              <th scope="col" className="left">Holding</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.name}>
                <td className="left wrap">
                  <div style={{ fontWeight: 500 }}>{labels[r.name] ?? r.name}</div>
                  <div className="muted" style={{ fontSize: 12 }}>{r.description}</div>
                </td>
                <td className="num">{fmtPct(shares[r.name] ?? 0, { sign: false })}</td>
                <td className={`num ${tone(r.return_7d)}`}>{fmtPct(r.return_7d)}</td>
                <td className={`num ${tone(r.return_30d)}`}>{fmtPct(r.return_30d)}</td>
                <td className={`num ${tone(r.return_90d)}`}>{fmtPct(r.return_90d)}</td>
                <td className="num">{fmtPct(r.volatility_30d, { sign: false })}</td>
                <td className="num">{fmtNum(r.sharpe_30d)}</td>
                <td className="num">{fmtDrawdown(r.drawdown)}</td>
                <td className="num">{fmtDrawdown(r.max_drawdown)}</td>
                <td className="num">{fmtNum(r.turnover_30d)}×</td>
                <td className="num">{fmtInt(r.days_live)}</td>
                <td className="left">{holding(r.weights)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

function holding(weights: Weights): string {
  const held = Object.entries(weights).filter(([, w]) => w > 0.0005);
  if (!held.length) return "cash";
  return held.map(([s, w]) => `${s} ${fmtPct(w, { sign: false, digits: 0 })}`).join(", ");
}
