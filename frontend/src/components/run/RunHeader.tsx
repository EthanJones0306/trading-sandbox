import { Link } from "react-router-dom";
import type { RunSummary } from "../../api";
import { fmtDate, fmtDays, fmtInt, fmtIso, fmtMoney, fmtPct, fmtPeriod, fmtSymbols } from "../../lib/format";
import { runVerdict } from "../../lib/runs";
import { SpecPills } from "./SpecPills";

export function RunHeader({ run }: { run: RunSummary }) {
  const { cost, run: info } = run;
  // Every provider and model that LLM agents or LLM allocators actually used in this run.
  const llmModels = [...new Set(
    run.agents
      .map((a) => (a.kind === "llm" ? a.extra : a.extra.allocator))
      .filter((x) => typeof x?.api_calls === "number")
      .map((x) => `${x?.provider ?? "anthropic"} · ${x?.model ?? "default model"}`),
  )];
  return (
    <div className="page-head">
      <nav className="crumbs" aria-label="Breadcrumb">
        <Link to="/">Overview</Link>
        <span aria-hidden="true">/</span>
        <span aria-current="page">{run.title}</span>
      </nav>
      <h1 className="page-title">{run.title}</h1>
      {run.description && <p className="secondary">{run.description}</p>}
      <p className="verdict">{runVerdict(run.agents, run.benchmark)}</p>
      <dl className="facts">
        <div>
          <dt>Period (UTC)</dt>
          <dd>
            {run.end_time == null && run.start_time != null ? (
              // A live session that has not processed a bar yet has no end.
              <>From {fmtDate(run.start_time)}</>
            ) : (
              <>{fmtPeriod(run.start_time, run.end_time)} <span className="muted">· {fmtDays(run.start_time, run.end_time)}</span></>
            )}
          </dd>
        </div>
        <div>
          <dt>Symbols</dt>
          <dd title={run.symbols?.join(", ")}>{fmtSymbols(run.symbols)}</dd>
        </div>
        <div>
          <dt>Starting cash</dt>
          <dd>{fmtMoney(run.starting_cash)}</dd>
        </div>
      </dl>
      <details className="run-details">
        <summary>Run details: bars, costs{llmModels.length ? ", LLM" : ""}{info ? " and how it was made" : ""}</summary>
        <dl className="facts">
          <div>
            <dt>Results file</dt>
            <dd><code>{run.id}</code></dd>
          </div>
          <div>
            <dt>Bars</dt>
            <dd>{fmtInt(run.n_bars)}{info ? ` × ${info.interval}` : ""}</dd>
          </div>
          <div>
            <dt>Costs</dt>
            <dd>
              {cost
                ? `${cost.fee_bps} bps fee · ${cost.slippage_bps} bps slippage · ${fmtPct(cost.maintenance_rate, { sign: false, digits: 2 })} maintenance`
                : "—"}
            </dd>
          </div>
          <div>
            <dt>Created</dt>
            <dd>{info ? `${fmtIso(info.created_at)} UTC` : `${fmtIso(run.modified)} UTC (file date)`}</dd>
          </div>
          {llmModels.length > 0 && (
            <div>
              <dt>LLM</dt>
              <dd>{llmModels.join(", ")}{info?.llm_effort ? ` · ${info.llm_effort} effort` : ""}</dd>
            </div>
          )}
        </dl>
        {info && (
          <div className="stack">
            <p className="muted">Made with <code>sandbox {info.command}</code> and {info.agents.length} agent specs:</p>
            <SpecPills
              groups={[
                { specs: info.agents },
                ...(info.swarm_specialists ? [{ label: "Swarm specialists", specs: info.swarm_specialists }] : []),
              ]}
            />
          </div>
        )}
      </details>
    </div>
  );
}
