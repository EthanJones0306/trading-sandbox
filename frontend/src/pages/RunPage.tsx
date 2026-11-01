import { useParams } from "react-router-dom";
import { api } from "../api";
import { Leaderboard } from "../components/run/Leaderboard";
import { RunCharts } from "../components/run/RunCharts";
import { RunHeader } from "../components/run/RunHeader";
import { RunKpis } from "../components/run/RunKpis";
import { EmptyState, ErrorState, Loading } from "../components/States";
import { useAsync } from "../hooks/useAsync";

export function RunPage() {
  const { id = "" } = useParams();
  const { data: run, error, reload } = useAsync(() => api.run(id), [id]);

  if (error) return <ErrorState error={error} onRetry={reload} />;
  if (!run || run.id !== id) return <Loading what={`run ${id}`} />;
  if (!run.agents.length) {
    return (
      <>
        <RunHeader run={run} />
        <EmptyState title="No agents in this run"><p>This results file has no agent results to show.</p></EmptyState>
      </>
    );
  }
  return (
    <>
      <RunHeader run={run} />
      <RunKpis run={run} />
      <Leaderboard run={run} />
      <RunCharts key={run.id} run={run} />
    </>
  );
}
