import { useState } from "react";
import { ApiError, api, type PmBet, type PmBlock, type PolymarketScorecard } from "../api";
import { Card } from "../components/Card";
import { EmptyState, ErrorState, Loading } from "../components/States";
import { StatTile } from "../components/StatTile";
import { useAsync } from "../hooks/useAsync";
import { useNow, usePolling } from "../hooks/usePolling";
import { fmtDateTime, fmtInt, fmtMoney, fmtNum, fmtPct, tone } from "../lib/format";
import { fmtRelative } from "../lib/live";

const REFRESH_MS = 60_000;

/** Polymarket crypto price markets: the volatility model's paper bets, its backtest and the live scan. */
export function PolymarketPage() {
  const { data, error, loading, reload, refresh } = useAsync((signal) => api.polymarket(signal), []);
  usePolling(refresh, REFRESH_MS, !error);
  const now = useNow(REFRESH_MS);
  const missing = error instanceof ApiError && error.status === 404;
  return (
    <>
      <div className="page-head">
        <h1>Polymarket</h1>
        <p className="secondary">
          Bitcoin and Ethereum price markets that resolve on Binance prices. A volatility model (the maths behind
          options pricing) estimates each market's chance, and paper bets are placed at the real asks, after
          Polymarket's taker fee, when the model's edge is big enough. Fake money only.
        </p>
      </div>
      {missing ? (
        <EmptyState title="No Polymarket results yet">
          <p>
            No paper bets have been placed yet. They appear here once the <code>polymarket</code> service has run. To
            run a round by hand: <code>python -m sandbox polymarket paper</code>.
          </p>
        </EmptyState>
      ) : error ? (
        <ErrorState error={error} onRetry={reload} />
      ) : loading && !data ? (
        <Loading what="Polymarket results" />
      ) : data ? (
        <div className="stack">
          <Paper data={data} />
          {data.backtest && <Backtest bt={data.backtest} />}
          <Bets bets={data.bets} now={now} />
          <Scan data={data} now={now} />
        </div>
      ) : null}
    </>
  );
}

function Paper({ data }: { data: PolymarketScorecard }) {
  const p = data.paper;
  return (
    <div className="tiles compact">
      <StatTile label="Paper bets" value={fmtInt(p.bets)} note={`${fmtInt(p.open)} open, ${fmtInt(p.settled)} settled`} />
      <StatTile label="Won" value={p.settled ? fmtPct(p.wins / p.settled, { sign: false }) : "—"} note={`${fmtInt(p.wins)} of ${fmtInt(p.settled)}`} />
      <StatTile label="Profit" value={p.settled ? fmtMoney(p.pnl) : "—"} tone={tone(p.pnl)}
        note={p.roi == null ? "after fees, once bets settle" : `${fmtPct(p.roi)} of ${fmtMoney(p.staked)} staked`} />
      <StatTile label="Brier: model / market" value={p.brier_model == null ? "—" : `${fmtNum(p.brier_model, 3)} / ${fmtNum(p.brier_market, 3)}`}
        note="on settled bets; lower is better" />
    </div>
  );
}

function Backtest({ bt }: { bt: NonNullable<PolymarketScorecard["backtest"]> }) {
  const rows: [string, string, PmBlock][] = [];
  for (const [mult, r] of Object.entries(bt.by_vol_mult)) {
    for (const [kind, b] of Object.entries(r.by_kind)) rows.push([mult, kind, b]);
  }
  return (
    <Card
      id="backtest"
      title="Backtest on resolved markets"
      sub={`${fmtInt(bt.markets)} daily markets, ${bt.start} to ${bt.end}. "Contested" markets were priced 3-97% at the decision; Brier score is lower when better calibrated. Bets assume a 1¢ spread plus the real fee, at last-traded prices that may not have been available to buy.`}
      flush
    >
      <div className="table-scroll" tabIndex={0} role="region" aria-labelledby="backtest-title">
        <table>
          <thead>
            <tr>
              <th scope="col" className="left">Volatility ×</th>
              <th scope="col" className="left">Market</th>
              <th scope="col">Contested</th>
              <th scope="col">Brier model</th>
              <th scope="col">Brier market</th>
              <th scope="col">Bets</th>
              <th scope="col">Profit</th>
              <th scope="col">Return</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(([mult, kind, b]) => (
              <tr key={`${mult}-${kind}`}>
                <td className="left">{mult}</td>
                <th scope="row" className="left">{kind === "hit" ? "Hit (touch)" : "Above (close)"}</th>
                <td className="num">{fmtInt(b.contested)}</td>
                <td className={`num ${b.brier_model != null && b.brier_market != null && b.brier_model < b.brier_market ? "up" : ""}`}>{fmtNum(b.brier_model, 4)}</td>
                <td className="num">{fmtNum(b.brier_market, 4)}</td>
                <td className="num">{fmtInt(b.bets)}</td>
                <td className={`num ${tone(b.pnl)}`}>{fmtMoney(b.pnl)}</td>
                <td className={`num ${tone(b.roi)}`}>{fmtPct(b.roi)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

function Bets({ bets, now }: { bets: PmBet[]; now: number }) {
  const [open, setOpen] = useState<string | null>(null);
  return (
    <Card id="bets" title="Paper bets" sub="Newest first. Each is $100 of fake money at the live ask, fee included. Click a bet for the model's reasoning." flush>
      {bets.length === 0 ? (
        <p className="muted pad">No paper bets yet.</p>
      ) : (
        <div className="table-scroll" tabIndex={0} role="region" aria-labelledby="bets-title">
          <table>
            <thead>
              <tr>
                <th scope="col" className="left">Placed</th>
                <th scope="col" className="left">Market</th>
                <th scope="col">Bet</th>
                <th scope="col">Model</th>
                <th scope="col">Market</th>
                <th scope="col" className="left">Status</th>
                <th scope="col">Result</th>
              </tr>
            </thead>
            <tbody>
              {bets.map((b) => [
                <tr key={b.id} className={b.why ? "clickable" : undefined} onClick={() => b.why && setOpen(open === b.id ? null : b.id)}>
                  <td className="left">{fmtDateTime(b.time)}</td>
                  <th scope="row" className="left" style={{ fontWeight: "inherit", whiteSpace: "normal" }}>{b.question}</th>
                  <td className="num">{b.side.toUpperCase()} @ {fmtNum(b.price, 3)}</td>
                  <td className="num">{fmtPct(b.p_model, { sign: false })}</td>
                  <td className="num">{fmtPct(b.p_market, { sign: false })}</td>
                  <td className="left">{b.settled ? (b.settled.won ? "won" : "lost") : `resolves ${fmtRelative(b.resolves, now).replace(" ago", "")}`}</td>
                  <td className={`num ${b.settled ? tone(b.settled.pnl) : ""}`}>{b.settled ? fmtMoney(b.settled.pnl) : "—"}</td>
                </tr>,
                open === b.id && b.why ? (
                  <tr key={`${b.id}-why`} className="detail-row"><td colSpan={7}><p>{b.why}</p></td></tr>
                ) : null,
              ])}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

function Scan({ data, now }: { data: PolymarketScorecard; now: number }) {
  return (
    <Card id="scan" title="Latest scan" sub={`Open markets, ${fmtRelative(data.updated, now)}. Bets only go on daily markets (the ones the backtest tested).`} flush>
      <div className="table-scroll" tabIndex={0} role="region" aria-labelledby="scan-title">
        <table>
          <thead>
            <tr>
              <th scope="col" className="left">Market</th>
              <th scope="col">Model</th>
              <th scope="col">Bid / ask</th>
              <th scope="col">Best bet</th>
            </tr>
          </thead>
          <tbody>
            {data.scan.map((r, i) => (
              <tr key={i}>
                <th scope="row" className="left" style={{ fontWeight: "inherit", whiteSpace: "normal" }}>{r.question}</th>
                <td className="num">{fmtPct(r.p_model, { sign: false })}</td>
                <td className="num">{r.best_bid == null ? "—" : `${fmtNum(r.best_bid, 3)} / ${fmtNum(r.best_ask, 3)}`}</td>
                <td className="num">{r.bet ? `${r.bet.side.toUpperCase()} @ ${fmtNum(r.bet.price, 3)}, ${fmtPct(r.bet.expected_return, { digits: 0 })}` : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}
