import { useState } from "react";
import type { DecisionLogEntry } from "../../api";
import { fmtDateTime, fmtInt } from "../../lib/format";
import { Card } from "../Card";

const PAGE = 15;

/** The decision behind a trade: the latest logged decision before the fill (orders fill at the next bar). */
export function decisionFor(log: DecisionLogEntry[], time: number): DecisionLogEntry | undefined {
  let lo = 0;
  let hi = log.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if ((log[mid]?.time ?? Infinity) < time) lo = mid + 1;
    else hi = mid;
  }
  return lo > 0 ? log[lo - 1] : undefined;
}

/** Every decision that placed orders, newest first, with the agent's reasoning. */
export function DecisionLog({ log }: { log: DecisionLogEntry[] }) {
  const [shown, setShown] = useState(PAGE);
  const newest = [...log].reverse();
  return (
    <Card
      id="decision-log"
      title="Decision log"
      sub={`${fmtInt(log.length)} decisions that traded, newest first, each with the agent's reasoning. Orders fill at the next bar's open. Times are UTC.`}
    >
      {newest.length === 0 ? (
        <p className="muted">No trading decisions were logged{log.length === 0 ? " (results from before decision logging was added have none)" : ""}.</p>
      ) : (
        <>
          <ol className="timeline">
            {newest.slice(0, shown).map((d, i) => (
              <li className="decision" key={`${d.time}-${i}`}>
                <div className="decision-head">
                  <time dateTime={new Date(d.time).toISOString()}>{fmtDateTime(d.time)}</time>
                  <span className="muted small">{d.orders.join(" · ")}</span>
                </div>
                <p className="rationale">{d.reason ?? <span className="muted">No reason recorded.</span>}</p>
              </li>
            ))}
          </ol>
          {shown < newest.length && (
            <button type="button" className="btn" onClick={() => setShown((n) => n + PAGE)}>
              Show {Math.min(PAGE, newest.length - shown)} more of {newest.length - shown}
            </button>
          )}
        </>
      )}
    </Card>
  );
}
