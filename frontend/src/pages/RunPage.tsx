import { useParams } from "react-router-dom";
import { api } from "../api";
import { Leaderboard } from "../components/run/Leaderboard";
import { LiveCard, LiveWaiting } from "../components/run/LiveCard";
import { RunCharts } from "../components/run/RunCharts";
import { RunHeader } from "../components/run/RunHeader";
import { RunKpis } from "../components/run/RunKpis";
import { SplitCard } from "../components/run/SplitCard";
import { EmptyState, ErrorState, Loading } from "../components/States";
import { useAsync } from "../hooks/useAsync";
import { useNow, usePolling } from "../hooks/usePolling";
import { isLiveRun, liveState } from "../lib/live";
import { LIVE_REFRESH_MS } from "../lib/polling";

export function RunPage() {
  const { id = "" } = useParams();
  const { data: run, error, reload, refresh } = useAsync((_signal, { fresh }) => api.run(id, { fresh }), [id]);
  const current = run && run.id === id ? run : undefined;
  const live = current ? isLiveRun(current) : false;
  // Live sessions gain a bar every interval: re-fetch in the background (only while the tab is visible).
  usePolling(refresh, LIVE_REFRESH_MS, live && !error);
  const now = useNow(30_000);

  if (error) return <ErrorState error={error} onRetry={reload} />;
  if (!current) return <Loading what={`run ${id}`} />;
  if (!current.agents.length) {
    return (
      <>
        <RunHeader run={current} />
        {live ? (
          <>
            <LiveCard run={current} />
            <LiveWaiting run={current} />
          </>
        ) : (
          <EmptyState title="No agents in this run"><p>This results file has no agent results to show.</p></EmptyState>
        )}
      </>
    );
  }
  // A healthy session's status is detail; a broken one's is the first thing to see.
  const state = live ? liveState(current.live ?? null, now) : null;
  const trouble = state === "error" || state === "stale" || state === "unknown";
  return (
    <>
      <RunHeader run={current} />
      {live && trouble && <LiveCard run={current} />}
      <RunKpis run={current} />
      <Leaderboard run={current} />
      {live && !trouble && <LiveCard run={current} />}
      <SplitCard run={current} />
      <RunCharts key={current.id} run={current} />
    </>
  );
}
