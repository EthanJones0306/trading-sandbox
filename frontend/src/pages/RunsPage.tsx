import { ChevronRight } from "lucide-react";
import { useMemo } from "react";
import { Link } from "react-router-dom";
import { api, type RunHeader } from "../api";
import { LiveBadge } from "../components/Badges";
import { EmptyState, ErrorState, Loading } from "../components/States";
import { StatTile } from "../components/StatTile";
import { useAsync } from "../hooks/useAsync";
import { useNow, usePolling } from "../hooks/usePolling";
import { fmtBytes, fmtDate, fmtDateTime, fmtIso, fmtPct, fmtPeriod, fmtPts, tone, benchmarkLabel, fmtSymbols } from "../lib/format";
import { fmtRelative, isLiveRun, liveFirst, liveInterval, liveState } from "../lib/live";
import { LIVE_REFRESH_MS } from "../lib/polling";

export function RunsPage() {
  const { data, error, loading, reload, refresh } = useAsync((signal) => api.runs(signal), []);
  // New results files and live sessions' progress show up without a manual refresh.
  usePolling(refresh, LIVE_REFRESH_MS, !error);
  const runs = useMemo(() => (data ? liveFirst(data) : undefined), [data]);
  const now = useNow(30_000);
  const live = runs?.filter(isLiveRun) ?? [];
  const backtests = runs?.filter((r) => !isLiveRun(r)) ?? [];
  const running = live.filter((r) => ["running", "waiting"].includes(liveState(r.live ?? null, now)));
  const top = live.reduce<RunHeader | null>(
    (best, r) => ((r.best?.total_return ?? -Infinity) > (best?.best?.total_return ?? -Infinity) ? r : best), null);
  const ahead = live.filter((r) => r.benchmark_return != null && (r.best?.total_return ?? -Infinity) > r.benchmark_return);

  return (
    <>
      <div className="page-head">
        <h1>Overview</h1>
        <p className="secondary">
          Trading agents on paper money: live sessions trading real market prices as they arrive, and backtests on
          history. Nothing here places a real order.
        </p>
      </div>
      {error ? (
        <ErrorState error={error} onRetry={reload} />
      ) : loading && !data ? (
        <Loading what="runs" />
      ) : !runs?.length ? (
        <EmptyState title="No runs yet">
          <p>
            Backtest some agents from the project root and write the results into <code>results/</code>, for example{" "}
            <code>
              python -m sandbox run --symbols BTCUSDT ETHUSDT --start 2025-01-01 --end 2026-01-01 --agents buy_and_hold
              dual_momentum swarm --out results/my-run.json
            </code>
            , or try synthetic prices with <code>python -m sandbox demo --out results/demo.json</code>. Then refresh this
            page.
          </p>
        </EmptyState>
      ) : (
        <div className="stack">
          {live.length > 0 && (
            <>
              <div className="tiles compact">
                <StatTile label="Live sessions" value={`${running.length} of ${live.length}`} note="running now" />
                <StatTile
                  label="Best live agent"
                  value={fmtPct(top?.best?.total_return ?? null)}
                  tone={tone(top?.best?.total_return ?? null)}
                  note={top?.best ? `${top.best.name} · ${top.id.replace(/^live-/, "")}` : "no trades yet"}
                />
                <StatTile label="Ahead of benchmark" value={`${ahead.length} of ${live.length}`} note="sessions whose best agent leads" />
                <StatTile label="Backtests" value={String(backtests.length)} note="results on history" />
              </div>
              <section className="stack" aria-labelledby="live-heading">
                <h2 id="live-heading" className="section-title">Live sessions</h2>
                <div className="run-grid">{live.map((run) => <RunCard key={run.id} run={run} />)}</div>
              </section>
            </>
          )}
          {backtests.length > 0 && (
            <section className="stack" aria-labelledby="backtests-heading">
              <h2 id="backtests-heading" className="section-title">
                Backtests <span className="muted">newest first</span>
              </h2>
              <div className="run-grid">{backtests.map((run) => <RunCard key={run.id} run={run} />)}</div>
            </section>
          )}
        </div>
      )}
    </>
  );
}

function LiveStrip({ run }: { run: RunHeader }) {
  const now = useNow(30_000);
  const live = run.live ?? null;
  const state = liveState(live, now);
  return (
    <div className="run-live">
      <LiveBadge state={state} />
      <span className="run-live-text">
        {live?.last_bar_time != null
          ? <>Last bar {fmtDateTime(live.last_bar_time)} UTC <span className="muted">· {fmtRelative(live.last_bar_time, now)}</span></>
          : live?.next_bar_due != null
            ? <>First bar {live.next_bar_due > now ? "due" : "was due"} {fmtRelative(live.next_bar_due, now)}</>
            : "No bars yet"}
      </span>
    </div>
  );
}

function RunCard({ run }: { run: RunHeader }) {
  const best = run.best?.total_return ?? null;
  const beat = best !== null && run.benchmark_return !== null ? best - run.benchmark_return : null;
  const live = isLiveRun(run);
  return (
    <Link to={`/runs/${encodeURIComponent(run.id)}`} className={`card run-card${live ? " run-card-live" : ""}`}>
      <div className="run-card-title">
        <span>{run.id}</span>
        <ChevronRight size={18} aria-hidden="true" />
      </div>
      {live && <LiveStrip run={run} />}
      <div className="run-meta">
        <span>
          {live && run.end_time == null
            ? run.start_time != null ? `From ${fmtDate(run.start_time)}` : "Not started"
            : fmtPeriod(run.start_time, run.end_time)}
        </span>
        <span title={run.symbols?.join(", ")}>{fmtSymbols(run.symbols)}</span>
        <span>{run.n_agents} agents</span>
      </div>
      <div className="run-compare">
        <div>
          <div className="label">Best agent</div>
          <div className={`value ${tone(best)}`}>{fmtPct(best)}</div>
          <div className="name" title={run.best?.name}>{run.best?.name ?? "—"}</div>
        </div>
        <div>
          <div className="label">Benchmark</div>
          <div className={`value ${tone(run.benchmark_return)}`}>{fmtPct(run.benchmark_return)}</div>
          <div className="name">
            {beat === null ? benchmarkLabel(run.benchmark_symbol).toLowerCase() : `best agent ${fmtPts(beat)}`}
          </div>
        </div>
      </div>
      <div className="run-foot">
        <span>Modified {fmtIso(run.modified)} UTC</span>
        <span>
          {run.run ? `${run.run.command} · ${liveInterval(run) ?? run.run.interval}` : live ? "live" : "older file"} ·{" "}
          {fmtBytes(run.file_size)}
        </span>
      </div>
    </Link>
  );
}
