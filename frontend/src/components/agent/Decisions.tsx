import { useState, type ReactNode } from "react";
import type { LlmDecision, SwarmDecision, Weights } from "../../api";
import { fmtDateTime, fmtPct } from "../../lib/format";
import { Card } from "../Card";

const PAGE = 20;

function Timeline<T extends { time: number; rationale: string; source: string; served_by: string | null }>({
  items, render,
}: { items: T[]; render: (item: T) => ReactNode }) {
  const [shown, setShown] = useState(PAGE);
  if (!items.length) return <p className="muted">No decisions were recorded.</p>;
  return (
    <>
      <ol className="timeline">
        {items.slice(0, shown).map((d, i) => (
          <li className="decision" key={`${d.time}-${i}`}>
            <div className="decision-head">
              <time dateTime={new Date(d.time).toISOString()}>{fmtDateTime(d.time)}</time>
              <span className="badge">{d.source}</span>
              {d.served_by && <span>{d.served_by}</span>}
            </div>
            {d.rationale && <p className="rationale">{d.rationale}</p>}
            {render(d)}
          </li>
        ))}
      </ol>
      {shown < items.length && (
        <button type="button" className="btn" onClick={() => setShown((n) => n + PAGE)}>
          Show {Math.min(PAGE, items.length - shown)} more of {items.length - shown}
        </button>
      )}
    </>
  );
}

function WeightChips({ weights }: { weights: Weights }) {
  const entries = Object.entries(weights);
  const cash = 1 - entries.reduce((s, [, w]) => s + w, 0);
  return (
    <div className="weights">
      {entries.map(([k, w]) => (
        <span className="weight" key={k}>{k} <strong>{fmtPct(w, { sign: false })}</strong></span>
      ))}
      {cash > 0.0005 && <span className="weight">Cash <strong>{fmtPct(cash, { sign: false })}</strong></span>}
    </div>
  );
}

const same = (a: Weights, b: Weights) =>
  Object.keys({ ...a, ...b }).every((k) => Math.abs((a[k] ?? 0) - (b[k] ?? 0)) < 1e-6);

export function LlmDecisions({ decisions }: { decisions: LlmDecision[] }) {
  return (
    <Card id="decisions" title="Decisions" sub={`${decisions.length} target-weight decisions, oldest first. Times are UTC.`}>
      <Timeline
        items={decisions}
        render={(d) => (
          <>
            <WeightChips weights={d.weights} />
            {d.after_risk_limits && !same(d.weights, d.after_risk_limits) && (
              <div>
                <div className="eyebrow">After risk limits</div>
                <WeightChips weights={d.after_risk_limits} />
              </div>
            )}
          </>
        )}
      />
    </Card>
  );
}

export function SwarmDecisions({ decisions, labels }: { decisions: SwarmDecision[]; labels: Record<string, string> }) {
  return (
    <Card id="decisions" title="Allocator decisions" sub="What the model asked for and what the swarm applied after its limits. Times are UTC.">
      <Timeline
        items={decisions}
        render={(d) => {
          const names = Object.keys({ ...d.requested, ...d.allocation });
          return (
            <div className="table-scroll">
              <table className="mini-table">
                <thead>
                  <tr>
                    <th scope="col" className="left">Specialist</th>
                    <th scope="col">Requested</th>
                    <th scope="col">Applied</th>
                  </tr>
                </thead>
                <tbody>
                  {names.map((n) => {
                    const req = d.requested[n] ?? 0;
                    const app = d.allocation[n] ?? 0;
                    return (
                      <tr key={n}>
                        <td className="left">{labels[n] ?? n}</td>
                        <td className="num">{fmtPct(req, { sign: false })}</td>
                        <td className={`num${Math.abs(req - app) > 1e-6 ? " changed" : ""}`}>{fmtPct(app, { sign: false })}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          );
        }}
      />
    </Card>
  );
}
