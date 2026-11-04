import { CircleAlert, Hourglass, TriangleAlert } from "lucide-react";
import type { LiveInfo, RunSummary } from "../../api";
import { useNow } from "../../hooks/usePolling";
import { fmtDateTime, fmtDecimal, fmtInt, parseIssue } from "../../lib/format";
import { fmtCountdown, fmtRelative, fmtSpan, liveInterval, liveState, type LiveState } from "../../lib/live";
import { LiveBadge } from "../Badges";
import { Card } from "../Card";

const RECENT_ISSUES = 5;

function headline(state: LiveState, live: LiveInfo | null, interval: string | null, now: number): string {
  const every = interval ? `each ${interval} bar` : "each bar";
  switch (state) {
    case "running":
      return `Running: the agents trade ${every} as it closes.`;
    case "waiting":
      return "Waiting for the first bar to close. Results appear once it has.";
    case "error":
      return "Error: the live runner reported a problem with this session.";
    case "stale":
      return `Stale: no update for ${live?.updated_at ? fmtSpan(now - live.updated_at) : "a while"}. The live runner has probably stopped.`;
    default:
      return "The results file has no status for this session yet.";
  }
}

/** Status of a live session: what the runner is doing, its clock, and anything it reported. */
export function LiveCard({ run }: { run: RunSummary }) {
  const now = useNow(1000);
  const live = run.live ?? null;
  const interval = liveInterval(run);
  const state = liveState(live, now);
  const prices = Object.entries(live?.latest_prices ?? {}).filter(([, p]) => typeof p === "number");
  const issues = (live?.issues ?? []).slice(-RECENT_ISSUES).reverse();
  const message = live?.message?.trim();

  return (
    <Card
      id="live"
      title={<span className="live-title">Live session{live?.name ? <code>{live.name}</code> : null}<LiveBadge state={state} /></span>}
      sub={headline(state, live, interval, now)}
    >
      <div className="stack">
        {state === "stale" && (
          <div className="callout" role="status">
            <TriangleAlert size={16} aria-hidden="true" />
            <div>
              Start the live runner again with <code>docker compose up -d</code> (or{" "}
              <code>python -m sandbox live run --all</code> outside Docker).
            </div>
          </div>
        )}
        {state === "error" && message && (
          <div className="callout critical" role="alert">
            <CircleAlert size={16} aria-hidden="true" />
            <div>{message}</div>
          </div>
        )}

        <dl className="facts">
          <div>
            <dt>Started (UTC)</dt>
            <dd>{fmtDateTime(live?.started_at)} <span className="muted">· {fmtRelative(live?.started_at, now)}</span></dd>
          </div>
          <div>
            <dt>Last bar (UTC)</dt>
            <dd>
              {live?.last_bar_time != null ? (
                <>{fmtDateTime(live.last_bar_time)} <span className="muted">· {fmtRelative(live.last_bar_time, now)}</span></>
              ) : (
                <span className="muted">none yet</span>
              )}
            </dd>
          </div>
          <div>
            <dt>Next bar due (UTC)</dt>
            <dd>
              {fmtDateTime(live?.next_bar_due)}{" "}
              <span className={state === "stale" ? "muted" : "countdown"}>· {fmtCountdown(live?.next_bar_due, now)}</span>
            </dd>
          </div>
          <div>
            <dt>Bars processed</dt>
            <dd>{fmtInt(live?.bars_processed)}{interval ? <span className="muted"> × {interval}</span> : null}</dd>
          </div>
          <div>
            <dt>Last update</dt>
            <dd>{fmtRelative(live?.updated_at, now)}</dd>
          </div>
        </dl>

        {prices.length > 0 && (
          <div>
            <div className="eyebrow">Latest prices</div>
            <div className="price-list">
              {prices.map(([symbol, price]) => (
                <span key={symbol} className="price-chip">
                  <span className="muted">{symbol}</span> {fmtDecimal(price, price >= 100 ? 2 : 6)}
                </span>
              ))}
            </div>
          </div>
        )}

        {message && state !== "error" && <p className="live-message">{message}</p>}

        {issues.length > 0 && (
          <div>
            <div className="eyebrow">Recent issues{(live?.issues?.length ?? 0) > RECENT_ISSUES ? ` (latest ${RECENT_ISSUES} of ${live?.issues?.length})` : ""}</div>
            <ul className="issue-list">
              {issues.map((issue, i) => {
                const { time, text } = parseIssue(issue);
                return (
                  <li key={`${i}-${issue}`}>
                    {time !== null && <span className="muted">{fmtDateTime(time)} · </span>}
                    {text}
                  </li>
                );
              })}
            </ul>
          </div>
        )}
      </div>
    </Card>
  );
}

/** Shown instead of the charts and tables until a live session has processed its first bar. */
export function LiveWaiting({ run }: { run: RunSummary }) {
  const now = useNow(1000);
  const due = run.live?.next_bar_due ?? null;
  const interval = liveInterval(run);
  return (
    <div className="card state">
      <span className="state-icon"><Hourglass size={20} aria-hidden="true" /></span>
      <h2>Waiting for the first bar</h2>
      <p>
        {due !== null && due > now - 2 * 60_000 ? (
          <>
            The first {interval ?? ""} bar closes at <strong>{fmtDateTime(due)} UTC</strong> ({fmtCountdown(due, now)}).{" "}
          </>
        ) : due !== null ? (
          <>
            The first {interval ?? ""} bar was due at <strong>{fmtDateTime(due)} UTC</strong> ({fmtCountdown(due, now)}).{" "}
          </>
        ) : (
          "The session is waiting for its first bar to close. "
        )}
        Equity curves, the leaderboard and the charts appear here once the agents have traded it. This page refreshes
        every minute.
      </p>
    </div>
  );
}
