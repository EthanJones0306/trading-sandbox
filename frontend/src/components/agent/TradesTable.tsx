import { ArrowDownRight, ArrowUpRight, ChevronLeft, ChevronRight, Zap } from "lucide-react";
import { useState } from "react";
import { Fragment } from "react";
import { api, type DecisionLogEntry, type Fill, type FillKind } from "../../api";
import { decisionFor } from "./DecisionLog";
import { Orders, Reason } from "./Reason";
import { reasonSummary } from "../../lib/reason";
import { useAsync } from "../../hooks/useAsync";
import { fmtDateTime, fmtDecimal, fmtInt, fmtMoney, fmtSignedMoney, tone } from "../../lib/format";
import { Card } from "../Card";
import { ErrorState } from "../States";

export const TRADES_PAGE = 50;

const KIND: Record<FillKind, { label: string; side: "buy" | "sell" | "liq" }> = {
  spot_buy: { label: "Buy", side: "buy" },
  spot_sell: { label: "Sell", side: "sell" },
  open_long: { label: "Open long", side: "buy" },
  close_short: { label: "Close short", side: "buy" },
  open_short: { label: "Open short", side: "sell" },
  close_long: { label: "Close long", side: "sell" },
  liquidation: { label: "Liquidation", side: "liq" },
};
const OPENING = new Set<FillKind>(["spot_buy", "open_long", "open_short"]);
const ICON = { buy: ArrowUpRight, sell: ArrowDownRight, liq: Zap };

interface Props {
  runId: string;
  index: number;
  /** The first page, already loaded with the agent. */
  first: Fill[];
  total: number;
  /** The agent's decision log, to show why each trade was made. */
  decisions?: DecisionLogEntry[];
}

/** Every fill, paged on the server; the previous page stays visible (dimmed) while the next loads. */
export function TradesTable({ runId, index, first, total, decisions = [] }: Props) {
  const [offset, setOffset] = useState(0);
  const [open, setOpen] = useState<number | null>(null);
  const page = useAsync(
    (signal) => (offset === 0 ? Promise.resolve(first) : api.agent(runId, index, offset, TRADES_PAGE, signal).then((d) => d.fills)),
    [runId, index, offset, first],
  );
  const fills = page.data ?? first;
  const last = Math.min(offset + TRADES_PAGE, total);

  return (
    <Card id="trades" title="Trades" sub={`${fmtInt(total)} fills. Times are UTC.`} flush>
      {page.error ? (
        <div className="card-body"><ErrorState error={page.error} onRetry={page.reload} /></div>
      ) : total === 0 ? (
        <div className="card-body"><p className="muted">This agent never traded.</p></div>
      ) : (
        <>
          <div className={`table-scroll${page.loading ? " is-refreshing" : ""}`} tabIndex={0} role="region" aria-labelledby="trades-title" aria-busy={page.loading}>
            <table>
              <thead>
                <tr>
                  <th scope="col" className="left">Time</th>
                  <th scope="col" className="left">Side</th>
                  <th scope="col" className="left">Symbol</th>
                  <th scope="col">Quantity</th>
                  <th scope="col">Price</th>
                  <th scope="col">Value</th>
                  <th scope="col">Fee</th>
                  <th scope="col">Realized P&amp;L</th>
                  <th scope="col" className="left">Why</th>
                </tr>
              </thead>
              <tbody>
                {fills.map((f, i) => {
                  const kind = KIND[f.kind] ?? { label: f.kind, side: "liq" as const };
                  const Icon = ICON[kind.side];
                  const why = decisionFor(decisions, f.time);
                  const isOpen = open === offset + i;
                  return (
                    <Fragment key={`${offset}-${i}`}>
                    <tr>
                      <td className="left num">{fmtDateTime(f.time)}</td>
                      <td className="left">
                        <span className={`badge badge-${kind.side}`}>
                          <Icon size={12} aria-hidden="true" />
                          {kind.label}
                        </span>
                      </td>
                      <td className="left">{f.symbol}</td>
                      <td className="num">{fmtDecimal(f.quantity, 6)}</td>
                      <td className="num">{fmtMoney(f.price)}</td>
                      <td className="num">{fmtMoney(f.quantity * f.price)}</td>
                      <td className="num">{fmtMoney(f.fee)}</td>
                      <td className={`num ${OPENING.has(f.kind) && f.realized_pnl === 0 ? "muted" : tone(f.realized_pnl)}`}>
                        {OPENING.has(f.kind) && f.realized_pnl === 0 ? "—" : fmtSignedMoney(f.realized_pnl)}
                      </td>
                      <td className="left why-cell">
                        {f.kind === "liquidation" ? <span className="muted">Liquidated by the exchange</span> : why?.reason ? (
                          <button type="button" className="link-btn why-btn" aria-expanded={isOpen}
                            onClick={() => setOpen(isOpen ? null : offset + i)}>
                            {isOpen ? "Hide" : reasonSummary(why.reason, 70)}
                          </button>
                        ) : <span className="muted">—</span>}
                      </td>
                    </tr>
                    {isOpen && why?.reason && (
                      <tr className="detail-row">
                        <td colSpan={9}>
                          <div className="decision-head">
                            <span className="muted small">Decided {fmtDateTime(why.time)}</span>
                            <Orders orders={why.orders} />
                          </div>
                          <Reason reason={why.reason} />
                        </td>
                      </tr>
                    )}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
          <div className="pager">
            <span aria-live="polite">
              {fmtInt(offset + 1)}–{fmtInt(last)} of {fmtInt(total)}
            </span>
            <div className="pager-buttons">
              <button type="button" className="btn" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - TRADES_PAGE))}>
                <ChevronLeft size={14} aria-hidden="true" /> Previous
              </button>
              <button type="button" className="btn" disabled={last >= total} onClick={() => setOffset(offset + TRADES_PAGE)}>
 Next <ChevronRight size={14} aria-hidden="true" />
              </button>
            </div>
          </div>
        </>
      )}
    </Card>
  );
}
