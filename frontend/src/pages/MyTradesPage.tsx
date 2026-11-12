import { useState, type FormEvent } from "react";
import { api, type MyTrade } from "../api";
import { Card } from "../components/Card";
import { ErrorState, Loading } from "../components/States";
import { StatTile } from "../components/StatTile";
import { useAsync } from "../hooks/useAsync";
import { usePolling } from "../hooks/usePolling";
import { fmtDateTime, fmtInt, fmtMoney, fmtPct, tone } from "../lib/format";

const REFRESH_MS = 60_000;
const price = (x: number | null | undefined) =>
  x == null ? "—" : `$${x.toLocaleString(undefined, { maximumSignificantDigits: 6 })}`;

/** Ethan's trades: log your own paper trades at live prices and track them like the agents'. */
export function MyTradesPage() {
  const { data, error, loading, reload, refresh } = useAsync((signal) => api.myTrades(signal), []);
  usePolling(refresh, REFRESH_MS, !error);
  const open = data?.trades.filter((t) => t.status === "open") ?? [];
  const closed = data?.trades.filter((t) => t.status === "closed") ?? [];
  const s = data?.summary;
  return (
    <>
      <div className="page-head">
        <h1>Ethan&apos;s trades</h1>
        <p className="secondary">
          Log your own paper trades. Each one is recorded at the live price the moment you log it (Tiingo for stocks and
          ETFs, Binance for crypto pairs like BTCUSDT), so nothing can be backdated, and it&apos;s tracked here like the
          agents&apos; trades. Fake money only.
        </p>
      </div>
      <TradeForm onDone={reload} />
      {error ? (
        <ErrorState error={error} onRetry={reload} />
      ) : loading && !data ? (
        <Loading what="your trades" />
      ) : s ? (
        <div className="stack">
          <div className="tiles compact">
            <StatTile label="Open positions" value={fmtInt(s.open)} note={`${fmtMoney(s.exposure)} at entry`} />
            <StatTile label="Open P&L" value={fmtMoney(s.open_pnl)} tone={tone(s.open_pnl)} note="marked to live prices, after costs" />
            <StatTile label="Realized P&L" value={fmtMoney(s.realized_pnl)} tone={tone(s.realized_pnl)}
              note={s.closed ? `${fmtInt(s.wins)} of ${fmtInt(s.closed)} closed trades won` : "no closed trades yet"} />
          </div>
          <Positions trades={open} onDone={reload} />
          {closed.length > 0 && <Closed trades={closed} />}
        </div>
      ) : null}
    </>
  );
}

function TradeForm({ onDone }: { onDone: () => void }) {
  const [symbol, setSymbol] = useState("");
  const [side, setSide] = useState<"long" | "short">("long");
  const [amount, setAmount] = useState("1000");
  const [note, setNote] = useState("");
  const [stop, setStop] = useState("");
  const [target, setTarget] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setMessage(null);
    try {
      const t = await api.openTrade({
        symbol: symbol.trim().toUpperCase(), side, amount: Number(amount), note,
        ...(stop ? { stop: Number(stop) } : {}), ...(target ? { target: Number(target) } : {}),
      });
      setMessage({ ok: true, text: `Opened: ${t.side} ${t.symbol} ${fmtMoney(t.amount)} at ${price(t.price)} (${t.source}).` });
      setSymbol(""); setNote(""); setStop(""); setTarget("");
      onDone();
    } catch (err) {
      setMessage({ ok: false, text: err instanceof Error ? err.message : String(err) });
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card id="new-trade" title="New paper trade" sub="Priced live when you press Open trade. Stocks cost 0.02% a side; crypto 0.15%.">
      <form className="trade-form" onSubmit={submit}>
        <label>Symbol<input value={symbol} onChange={(e) => setSymbol(e.target.value)} placeholder="NVDA or BTCUSDT" required
          autoCapitalize="characters" spellCheck={false} maxLength={15} /></label>
        <fieldset className="side-toggle">
          <legend>Side</legend>
          {(["long", "short"] as const).map((v) => (
            <button key={v} type="button" className={`btn${side === v ? " active" : ""}`} aria-pressed={side === v}
              onClick={() => setSide(v)}>{v === "long" ? "Long (buy)" : "Short (sell)"}</button>
          ))}
        </fieldset>
        <label>Amount ($)<input type="number" min="1" step="any" value={amount} onChange={(e) => setAmount(e.target.value)} required /></label>
        <label>Stop (optional)<input type="number" min="0" step="any" value={stop} onChange={(e) => setStop(e.target.value)} placeholder="price" /></label>
        <label>Target (optional)<input type="number" min="0" step="any" value={target} onChange={(e) => setTarget(e.target.value)} placeholder="price" /></label>
        <label className="wide">Why (your thesis)<textarea value={note} onChange={(e) => setNote(e.target.value)} maxLength={500} rows={2}
          placeholder="e.g. Huang stepped down: expect more downside as the market reprices leadership risk" /></label>
        <div className="wide form-actions">
          <button type="submit" className="btn btn-primary" disabled={busy}>{busy ? "Getting the live price…" : "Open trade"}</button>
          {message && <p role="status" className={message.ok ? "up" : "down"}>{message.text}</p>}
        </div>
      </form>
    </Card>
  );
}

function Positions({ trades, onDone }: { trades: MyTrade[]; onDone: () => void }) {
  const [closing, setClosing] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  async function close(t: MyTrade) {
    if (!window.confirm(`Close your ${t.side} ${t.symbol} at the live price?`)) return;
    setClosing(t.id);
    setError(null);
    try {
      await api.closeTrade(t.id, "");
      onDone();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setClosing(null);
    }
  }
  return (
    <Card id="open-trades" title="Open positions" sub="Marked to live prices (refreshed every minute)." flush>
      {error && <p className="down pad" role="alert">{error}</p>}
      {trades.length === 0 ? <p className="muted pad">No open positions.</p> : (
        <div className="table-scroll" tabIndex={0} role="region" aria-labelledby="open-trades-title">
          <table>
            <thead>
              <tr>
                <th scope="col" className="left">Opened</th>
                <th scope="col" className="left">Position</th>
                <th scope="col">Size</th>
                <th scope="col">Entry</th>
                <th scope="col">Now</th>
                <th scope="col">P&amp;L</th>
                <th scope="col" className="left">Why</th>
                <th scope="col"><span className="visually-hidden">Close</span></th>
              </tr>
            </thead>
            <tbody>
              {trades.map((t) => (
                <tr key={t.id}>
                  <td className="left">{fmtDateTime(t.time)}</td>
                  <th scope="row" className="left">
                    <span className={t.side === "long" ? "up" : "down"}>{t.side === "long" ? "Long" : "Short"}</span> {t.symbol}
                    {t.hit && <span className="badge badge-warn" style={{ marginLeft: 6 }}>{t.hit} hit</span>}
                  </th>
                  <td className="num">{fmtMoney(t.amount)}</td>
                  <td className="num">{price(t.price)}</td>
                  <td className="num">{t.mark_error ? <span className="muted">unavailable</span> : price(t.mark)}</td>
                  <td className={`num ${tone(t.pnl)}`}>{t.pnl == null ? "—" : `${fmtMoney(t.pnl)} (${fmtPct(t.result)})`}</td>
                  <td className="left why-cell">{t.note || <span className="muted">—</span>}</td>
                  <td><button type="button" className="btn" disabled={closing === t.id} onClick={() => close(t)}>
                    {closing === t.id ? "Closing…" : "Close"}</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

function Closed({ trades }: { trades: MyTrade[] }) {
  return (
    <Card id="closed-trades" title="Closed trades" flush>
      <div className="table-scroll" tabIndex={0} role="region" aria-labelledby="closed-trades-title">
        <table>
          <thead>
            <tr>
              <th scope="col" className="left">Opened</th>
              <th scope="col" className="left">Position</th>
              <th scope="col">Size</th>
              <th scope="col">Entry</th>
              <th scope="col">Exit</th>
              <th scope="col">P&amp;L</th>
              <th scope="col" className="left">Why</th>
            </tr>
          </thead>
          <tbody>
            {trades.map((t) => (
              <tr key={t.id}>
                <td className="left">{fmtDateTime(t.time)}</td>
                <th scope="row" className="left">{t.side === "long" ? "Long" : "Short"} {t.symbol}</th>
                <td className="num">{fmtMoney(t.amount)}</td>
                <td className="num">{price(t.price)}</td>
                <td className="num">{price(t.exit_price)}</td>
                <td className={`num ${tone(t.pnl)}`}>{fmtMoney(t.pnl)} ({fmtPct(t.result)})</td>
                <td className="left why-cell">{t.note || "—"}{t.close_note ? ` · closed: ${t.close_note}` : ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}
