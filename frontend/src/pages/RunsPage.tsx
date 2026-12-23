import { ChevronDown, ChevronRight, CircleAlert, TriangleAlert } from "lucide-react";
import { useMemo } from "react";
import { Link } from "react-router-dom";
import { api, type RunHeader } from "../api";
import { EmptyState, ErrorState, Loading } from "../components/States";
import { StatTile } from "../components/StatTile";
import { useAsync } from "../hooks/useAsync";
import { useNow, usePolling } from "../hooks/usePolling";
import { fmtDate, fmtPct, fmtPeriod, fmtPts, tone, benchmarkLabel, fmtSymbols, fmtInt } from "../lib/format";
import { fmtCountdown, fmtRelative, fmtSpan, isLiveRun, liveInterval, liveState, type LiveState } from "../lib/live";
import { LIVE_REFRESH_MS } from "../lib/polling";
import { byAttention } from "../lib/runs";

/** Status words for the overview, written for someone glancing at it. */
const STATUS: Record<LiveState, { label: string; hint: string }> = {
  running: { label: "Running", hint: "Trading each new bar as it closes" },
  waiting: { label: "Waiting", hint: "Waiting for its first bar to close" },
  error: { label: "Error", hint: "The live runner reported a problem" },
  stale: { label: "Not updating", hint: "No update for longer than expected: the live runner has probably stopped" },
  unknown: { label: "Unknown", hint: "No status reported yet" },
};

const runPath = (run: RunHeader) => `/runs/${encodeURIComponent(run.id)}`;
const traded = (run: RunHeader) => (run.best?.n_trades ?? 1) > 0; // older servers don't send n_trades

export function RunsPage() {
  const { data, error, loading, reload, refresh } = useAsync((signal) => api.runs(signal), []);
  // New results files and live sessions' progress show up without a manual refresh.
  usePolling(refresh, LIVE_REFRESH_MS, !error);
  const now = useNow(30_000);
  const live = useMemo(() => byAttention((data ?? []).filter(isLiveRun), now), [data, now]);
  const backtests = useMemo(() => (data ?? []).filter((r) => !isLiveRun(r)), [data]);

  return (
    <>
      <div className="page-head">
        <h1>Overview</h1>
        <p className="secondary">
          How the live sessions are doing right now. Each one runs a team of agents on real market prices with paper
          money; nothing here places a real order.
        </p>
      </div>
      {error ? (
        <ErrorState error={error} onRetry={reload} />
      ) : loading && !data ? (
        <Loading what="sessions" />
      ) : !data?.length ? (
        <EmptyState title="Nothing to show yet">
          <p>
            Live sessions and backtests appear here once they have written results. Start the live sessions with{" "}
            <code>docker compose up -d</code>, or try a quick backtest on made-up prices with{" "}
            <code>python -m sandbox demo --out results/demo.json</code>.
          </p>
        </EmptyState>
      ) : (
        <div className="stack">
          {live.length > 0 ? <LiveOverview runs={live} now={now} /> : (
            <EmptyState title="No live sessions">
              <p>Live sessions show up here once the live service is running. Backtests are listed below.</p>
            </EmptyState>
          )}
          {backtests.length > 0 && <Backtests runs={backtests} open={live.length === 0} />}
        </div>
      )}
    </>
  );
}

function LiveOverview({ runs, now }: { runs: RunHeader[]; now: number }) {
  const states = runs.map((r) => liveState(r.live ?? null, now));
  const healthy = states.filter((s) => s === "running" || s === "waiting").length;
  const problems = runs.filter((_, i) => states[i] === "error" || states[i] === "stale");
  const withTrades = runs.filter((r) => r.best && traded(r));
  const top = withTrades.reduce<RunHeader | null>(
    (best, r) => ((r.best?.total_return ?? -Infinity) > (best?.best?.total_return ?? -Infinity) ? r : best), null);
  const compared = withTrades.filter((r) => r.benchmark_return != null);
  const ahead = compared.filter((r) => (r.best?.total_return ?? -Infinity) > (r.benchmark_return ?? Infinity));

  return (
    <>
      {problems.length > 0 && <ProblemsCallout runs={problems} now={now} />}
      <div className="tiles compact">
        <StatTile
          label="Sessions healthy"
          value={`${healthy} of ${runs.length}`}
          note={problems.length ? `${problems.length} need${problems.length === 1 ? "s" : ""} a look` : "all running normally"}
        />
        <StatTile
          label="Best live agent"
          value={fmtPct(top?.best?.total_return ?? null)}
          tone={tone(top?.best?.total_return ?? null)}
          note={top?.best ? `${top.best.label}, in ${top.title}` : "no agent has traded yet"}
        />
        <StatTile
          label="Beating their benchmark"
          value={compared.length ? `${ahead.length} of ${compared.length}` : "—"}
          note="sessions whose leading agent is ahead"
        />
      </div>
      <section className="card" aria-labelledby="live-heading">
        <div className="card-head">
          <div>
            <h2 id="live-heading">Live sessions</h2>
            <p className="card-sub">Problems first. Refreshes every minute. Open a session for its agents, charts and trades.</p>
          </div>
        </div>
        <ul className="session-list">
          {runs.map((run, i) => <SessionRow key={run.id} run={run} state={states[i] ?? "unknown"} now={now} />)}
        </ul>
      </section>
    </>
  );
}

function ProblemsCallout({ runs, now }: { runs: RunHeader[]; now: number }) {
  const critical = runs.some((r) => liveState(r.live ?? null, now) === "error");
  const Icon = critical ? CircleAlert : TriangleAlert;
  return (
    <div className={`callout${critical ? " critical" : ""}`} role="status">
      <Icon size={16} aria-hidden="true" />
      <div>
        <strong>{runs.length === 1 ? "1 session needs" : `${runs.length} sessions need`} a look.</strong>
        <ul className="plain-list">
          {runs.map((r) => {
            const state = liveState(r.live ?? null, now);
            const msg = r.live?.message?.trim();
            return (
              <li key={r.id}>
                <Link to={runPath(r)}>{r.title}</Link>:{" "}
                {state === "error"
                  ? `reported an error${msg ? ` (${msg})` : ""}.`
                  : `no update for ${r.live?.updated_at ? fmtSpan(now - r.live.updated_at) : "a while"}; the live runner has probably stopped.`}
              </li>
            );
          })}
        </ul>
        <p className="muted">
          Restarting it (<code>docker compose up -d</code> on the server) replays the missed bars, so no history is lost.
        </p>
      </div>
    </div>
  );
}

function SessionRow({ run, state, now }: { run: RunHeader; state: LiveState; now: number }) {
  const live = run.live ?? null;
  const best = run.best && traded(run) ? run.best : null;
  const ret = best?.total_return ?? null;
  const gap = ret !== null && run.benchmark_return != null ? ret - run.benchmark_return : null;
  const interval = liveInterval(run);
  return (
    <li>
      <Link to={runPath(run)} className={`session-row state-${state}`}>
        <span className="session-status" title={STATUS[state].hint}>
          <span className="status-dot" aria-hidden="true" />
          {STATUS[state].label}
        </span>
        <span className="session-name">
          <strong>{run.title}</strong>
          {run.description && <span className="session-about">{run.description}</span>}
          <span className="muted" title={run.symbols?.join(", ")}>
            {fmtSymbols(run.symbols)}{interval ? ` · ${interval} bars` : ""} · {fmtInt(run.n_agents)} agents
          </span>
        </span>
        <span className="session-lead">
          <span className="session-label">Leading agent</span>
          {best ? (
            <>
              <span className={`session-value ${tone(ret)}`}>{fmtPct(ret)}</span>
              <span className="muted session-agent" title={best.name}>{best.label}</span>
            </>
          ) : (
            <span className="muted">no trades yet</span>
          )}
        </span>
        <span className="session-bench">
          <span className="session-label">vs benchmark</span>
          <span className={`session-value ${tone(gap)}`}>{gap === null ? "—" : fmtPts(gap)}</span>
          <span className="muted" title={benchmarkLabel(run.benchmark_symbol)}>benchmark {fmtPct(run.benchmark_return)}</span>
        </span>
        <span className="session-time">
          <span className="session-label">Last bar</span>
          <span>{live?.last_bar_time != null ? fmtRelative(live.last_bar_time, now) : "none yet"}</span>
          <span className="muted">
            {state === "stale" || state === "error" ? `started ${fmtDate(live?.started_at ?? run.start_time)}`
              : `next ${fmtCountdown(live?.next_bar_due, now)}`}
          </span>
        </span>
        <ChevronRight className="session-chevron" size={18} aria-hidden="true" />
      </Link>
    </li>
  );
}

function Backtests({ runs, open }: { runs: RunHeader[]; open: boolean }) {
  return (
    <details className="card backtests" open={open}>
      <summary>
        <ChevronDown className="summary-chevron" size={18} aria-hidden="true" />
        <span>
          <span className="backtests-title">Backtests ({runs.length})</span>
          <span className="card-sub">Agents tested on past prices, newest first.</span>
        </span>
      </summary>
      <div className="run-grid backtests-body">{runs.map((run) => <BacktestCard key={run.id} run={run} />)}</div>
    </details>
  );
}

function BacktestCard({ run }: { run: RunHeader }) {
  const best = run.best && traded(run) ? run.best : null;
  const ret = best?.total_return ?? null;
  const gap = ret !== null && run.benchmark_return !== null ? ret - run.benchmark_return : null;
  return (
    <Link to={runPath(run)} className="card run-card">
      <div className="run-card-title">
        <span>{run.title}</span>
        <ChevronRight size={18} aria-hidden="true" />
      </div>
      {run.description && <p className="run-about">{run.description}</p>}
      <div className="run-meta">
        <span>{fmtPeriod(run.start_time, run.end_time)}</span>
        <span title={run.symbols?.join(", ")}>{fmtSymbols(run.symbols)}</span>
        <span>{run.n_agents} agents</span>
      </div>
      <div className="run-compare">
        <div>
          <div className="label">Leading agent</div>
          <div className={`value ${tone(ret)}`}>{fmtPct(ret)}</div>
          <div className="name" title={best?.name}>{best?.label ?? "no trades"}</div>
        </div>
        <div>
          <div className="label">Benchmark</div>
          <div className={`value ${tone(run.benchmark_return)}`}>{fmtPct(run.benchmark_return)}</div>
          <div className="name">{gap === null ? benchmarkLabel(run.benchmark_symbol).toLowerCase() : `leader ${fmtPts(gap)}`}</div>
        </div>
      </div>
    </Link>
  );
}
