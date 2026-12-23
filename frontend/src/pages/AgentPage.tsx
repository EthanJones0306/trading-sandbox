import { Link, useParams } from "react-router-dom";
import { api, type AgentDetail, type RunSummary } from "../api";
import { AgentCurves } from "../components/agent/AgentCurves";
import { LlmSection } from "../components/agent/LlmSection";
import { MetricTiles } from "../components/agent/MetricTiles";
import { ProblemsCard } from "../components/agent/ProblemsCard";
import { SettingsCard } from "../components/agent/SettingsCard";
import { SwarmSection } from "../components/agent/SwarmSection";
import { DecisionLog } from "../components/agent/DecisionLog";
import { TRADES_PAGE, TradesTable } from "../components/agent/TradesTable";
import { IssueBadge, KindBadge } from "../components/Badges";
import { ErrorState, Loading } from "../components/States";
import { useAsync } from "../hooks/useAsync";

export function AgentPage() {
  const { id = "", index: indexParam = "" } = useParams();
  const index = Number(indexParam);
  const detail = useAsync((signal) => api.agent(id, index, 0, TRADES_PAGE, signal), [id, index]);
  // The run summary (usually cached from the run view) supplies the benchmark and run context; optional.
  const run = useAsync(() => api.run(id), [id]);

  if (!Number.isInteger(index) || index < 0) {
    return <ErrorState error={new Error(`"${indexParam}" is not an agent number.`)} />;
  }
  if (detail.error) return <ErrorState error={detail.error} onRetry={detail.reload} />;
  const agent = detail.data;
  if (!agent || agent.index !== index || (run.loading && !run.data)) return <Loading what="agent" />;
  const summary = run.data?.id === id ? run.data : undefined;
  return <AgentView key={`${id}/${index}`} runId={id} agent={agent} run={summary} />;
}

function AgentView({ runId, agent, run }: { runId: string; agent: AgentDetail; run: RunSummary | undefined }) {
  const { extra } = agent;
  const endTime = run?.end_time ?? agent.equity_curve[agent.equity_curve.length - 1]?.[0] ?? null;
  return (
    <>
      <div className="page-head">
        <nav className="crumbs" aria-label="Breadcrumb">
          <Link to="/">Overview</Link>
          <span aria-hidden="true">/</span>
          <Link to={`/runs/${encodeURIComponent(runId)}`}>{run?.title ?? runId}</Link>
          <span aria-hidden="true">/</span>
          <span aria-current="page">{agent.label}</span>
        </nav>
        <h1 className="page-title">
          {agent.label}
          <KindBadge kind={agent.kind} />
          <IssueBadge errors={agent.errors.length} rejections={agent.rejections_total} />
        </h1>
        <p className="muted small">Recorded as <code>{agent.name}</code></p>
      </div>
      <MetricTiles metrics={agent.metrics} benchmark={run?.benchmark ?? null} fundingPaid={agent.extra.funding_paid} />
      <AgentCurves name={agent.label} curve={agent.equity_curve} benchmark={run?.benchmark_curve ?? null} />
      <ProblemsCard rejections={agent.rejections} total={agent.rejections_total} errors={agent.errors} />
      {agent.kind === "swarm" && <SwarmSection extra={extra} endTime={endTime} labels={agent.specialist_labels} />}
      {agent.kind === "llm" && <LlmSection extra={extra} symbols={run?.symbols ?? []} endTime={endTime} />}
      <SettingsCard extra={extra} />
      {extra.decision_log && <DecisionLog log={extra.decision_log} />}
      <TradesTable runId={runId} index={agent.index} first={agent.fills} total={agent.fills_total}
        decisions={extra.decision_log} />
    </>
  );
}
