import { useState } from "react";
import { api, type ResearchPrediction, type ResearchRun, type ResearchStats } from "../api";
import { Card } from "../components/Card";
import { EmptyState, ErrorState, Loading } from "../components/States";
import { StatTile } from "../components/StatTile";
import { ApiError } from "../api";
import { useAsync } from "../hooks/useAsync";
import { useNow, usePolling } from "../hooks/usePolling";
import { fmtDateTime, fmtInt, fmtPct, tone } from "../lib/format";
import { fmtRelative, fmtSpan } from "../lib/live";

const REFRESH_MS = 60_000;
const OVERDUE_MS = 13 * 3_600_000; // runs are every 6 hours: two missed runs and an hour's grace
const REGIME_TEXT: Record<string, string> = { risk_on: "Risk-on", neutral: "Neutral", risk_off: "Risk-off" };

/** The news research analyst: its latest view, every prediction, and how well they scored. */
export function ResearchPage() {
  const { data, error, loading, reload, refresh } = useAsync((signal) => api.research(signal), []);
  usePolling(refresh, REFRESH_MS, !error);
  const now = useNow(REFRESH_MS);
  const missing = error instanceof ApiError && error.status === 404;

  return (
    <>
      <div className="page-head">
        <h1>Research analyst</h1>
        <p className="secondary">
          An AI reads crypto and stock-market news, exchange announcements, sentiment, funding and flows every 6
          hours and writes predictions on coins and US stocks. The news_trader agent trades them, and every
          prediction is graded when its horizon ends.
        </p>
      </div>
      {missing ? (
        <EmptyState title="No research yet">
          <p>
            The analyst hasn&apos;t written a report yet. It runs every 6 hours as the <code>research</code> service, and
            its first predictions appear here after its first run. To run it once by hand:{" "}
            <code>python -m sandbox research once</code>.
          </p>
        </EmptyState>
      ) : error ? (
        <ErrorState error={error} onRetry={reload} />
      ) : loading && !data ? (
        <Loading what="research" />
      ) : data ? (
        <div className="stack">
          <div className="tiles compact">
            <StatTile label="Predictions" value={fmtInt(data.predictions)} note={`from ${fmtInt(data.runs)} runs`} />
            <StatTile label="Graded" value={fmtInt(data.overall.n)} note="horizon has passed" />
            <StatTile
              label="Hit rate"
              value={data.overall.n ? fmtPct(data.overall.hit_rate, { sign: false }) : "—"}
              note={data.overall.n > 0 && data.overall.n < 30 ? `only ${data.overall.n} graded: too few to judge` : "beat the round-trip cost"}
            />
            <StatTile
              label="Average result"
              value={data.overall.n ? fmtPct(data.overall.avg_result, { digits: 2 }) : "—"}
              tone={tone(data.overall.avg_result)}
              note="per prediction, signed by direction"
            />
          </div>
          {data.recent_runs[0] && <LatestRun run={data.recent_runs[0]} now={now} />}
          <Calibration buckets={data.by_conviction} graded={data.overall.n} />
          <Predictions rows={data.rows} now={now} />
        </div>
      ) : null}
    </>
  );
}

function LatestRun({ run, now }: { run: ResearchRun; now: number }) {
  const failed = Object.entries(run.source_errors ?? {});
  return (
    <Card
      id="latest"
      title="Latest view"
      sub={`${fmtDateTime(run.time)} UTC (${fmtRelative(run.time, now)}) · ${run.model ?? run.provider ?? "unknown model"}`}
    >
      <div className="stack">
        {now - run.time > OVERDUE_MS && (
          <div className="callout warning" role="alert">
            <div>
              <strong>No research run for {fmtSpan(now - run.time)}.</strong> Runs are due every 6 hours, so the
              research service has stopped or is failing. Check <code>docker compose logs research</code>.
            </div>
          </div>
        )}
        {run.error ? (
          <div className="callout critical" role="alert"><div><strong>The analyst failed this run.</strong> {run.error}</div></div>
        ) : (
          <>
            <p>
              {run.regime && <span className={`badge regime-${run.regime}`}>{REGIME_TEXT[run.regime]}</span>}{" "}
              {run.market_view}
            </p>
            {run.watchlist && run.watchlist.length > 0 && (
              <div>
                <div className="eyebrow">Watchlist</div>
                <ul className="plain-list">{run.watchlist.map((w, i) => <li key={i}>{w}</li>)}</ul>
              </div>
            )}
          </>
        )}
        <p className="muted small">
          Read {Object.entries(run.sources ?? {}).map(([k, v]) => `${k} (${v})`).join(", ") || "nothing"}
          {run.fear_greed != null && ` · Fear & Greed ${run.fear_greed}`}
          {failed.length > 0 && ` · unavailable: ${failed.map(([k]) => k).join(", ")}`}
        </p>
        {run.briefing && (
          <details>
            <summary>What it read (the full briefing)</summary>
            <pre className="briefing">{run.briefing}</pre>
          </details>
        )}
      </div>
    </Card>
  );
}

function Calibration({ buckets, graded }: { buckets: Record<string, ResearchStats>; graded: number }) {
  return (
    <Card
      id="calibration"
      title="Calibration"
      sub={graded ? "Does higher conviction win more often? A skilled analyst's hit rate rises with conviction." :
        "Filled in as predictions reach the end of their horizon."}
      flush
    >
      <div className="table-scroll" tabIndex={0} role="region" aria-labelledby="calibration-title">
        <table>
          <thead>
            <tr>
              <th scope="col" className="left">Conviction</th>
              <th scope="col">Graded</th>
              <th scope="col">Hit rate</th>
              <th scope="col">Average result</th>
            </tr>
          </thead>
          <tbody>
            {Object.entries(buckets).map(([bucket, s]) => (
              <tr key={bucket}>
                <th scope="row" className="left">{bucket}</th>
                <td className="num">{fmtInt(s.n)}</td>
                <td className="num">{s.n ? fmtPct(s.hit_rate, { sign: false }) : "—"}</td>
                <td className={`num ${tone(s.avg_result)}`}>{s.n ? fmtPct(s.avg_result, { digits: 2 }) : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

function Predictions({ rows, now }: { rows: ResearchPrediction[]; now: number }) {
  const [open, setOpen] = useState<string | null>(null);
  return (
    <Card id="predictions" title="Predictions" sub="Newest first. Click a row for its reasoning." flush>
      <div className="table-scroll" tabIndex={0} role="region" aria-labelledby="predictions-title">
        <table>
          <thead>
            <tr>
              <th scope="col" className="left">Made</th>
              <th scope="col" className="left">Call</th>
              <th scope="col">Conviction</th>
              <th scope="col">Horizon</th>
              <th scope="col">Price then</th>
              <th scope="col" className="left">Status</th>
              <th scope="col">Result</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((p) => {
              const result = p.status === "scored" ? p.result : p.result_so_far;
              const isOpen = open === p.id;
              return [
                <tr key={p.id} className="clickable" onClick={() => setOpen(isOpen ? null : p.id)}>
                  <td className="left">{fmtDateTime(p.made)}</td>
                  <th scope="row" className="left">
                    <button type="button" className="link-btn" aria-expanded={isOpen}
                      onClick={(e) => { e.stopPropagation(); setOpen(isOpen ? null : p.id); }}>
                      <span className={p.direction === "long" ? "up" : "down"}>{p.direction === "long" ? "Long" : "Short"}</span>{" "}
                      {p.asset.replace(/USDT$/, "")}
                    </button>
                  </th>
                  <td className="num">{p.conviction}/10</td>
                  <td className="num">{p.horizon_days}d</td>
                  <td className="num">{p.price == null ? "—" : `$${p.price.toLocaleString(undefined, { maximumSignificantDigits: 6 })}`}</td>
                  <td className="left">
                    {p.status === "open" ? `open, ends ${fmtRelative(p.expires, now).replace(" ago", "")}` :
                      p.status === "scored" ? (p.hit ? "hit" : "miss") : p.status}
                  </td>
                  <td className={`num ${tone(result)}`}>
                    {result == null ? "—" : fmtPct(result, { digits: 2 })}{p.status === "open" && result != null ? " so far" : ""}
                  </td>
                </tr>,
                isOpen && (
                  <tr key={`${p.id}-why`} className="detail-row">
                    <td colSpan={7}>
                      <p><strong>Why:</strong> {p.catalyst}</p>
                      <p><strong>Wrong if:</strong> {p.invalidation}</p>
                    </td>
                  </tr>
                ),
              ];
            })}
          </tbody>
        </table>
      </div>
    </Card>
  );
}
