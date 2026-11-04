import { CircleAlert } from "lucide-react";
import type { LlmUsage } from "../../api";
import { fmtCompact, fmtDateTime, fmtInt, fmtMoney, parseIssue } from "../../lib/format";
import { Card } from "../Card";

/** LLM calls, cache hits, tokens and estimated cost for an LLM agent or an LLM allocator. */
export function UsageCard({ usage, title = "LLM usage" }: { usage: Partial<LlmUsage>; title?: string }) {
  const served = Object.entries(usage.served_by ?? {});
  const chain = Object.entries(usage.by_provider ?? {});
  const issues = usage.issues ?? [];
  const cost = usage.est_cost_usd;
  return (
    <Card id="usage" title={title} sub={[usage.model, usage.effort && `${usage.effort} effort`].filter(Boolean).join(" · ")}>
      <div className="stack">
        {usage.disabled && (
          <div className="callout critical" role="alert">
            <CircleAlert size={16} aria-hidden="true" />
            <div><strong>LLM calls stopped during this run.</strong> {usage.disabled}</div>
          </div>
        )}
        <dl className="facts">
          <div><dt>API calls</dt><dd className="num">{fmtInt(usage.api_calls)}</dd></div>
          <div><dt>Cache hits</dt><dd className="num">{fmtInt(usage.cache_hits)}</dd></div>
          <div><dt>Input tokens</dt><dd className="num">{fmtCompact(usage.input_tokens)}</dd></div>
          <div><dt>Output tokens</dt><dd className="num">{fmtCompact(usage.output_tokens)}</dd></div>
          <div>
            <dt>Estimated cost</dt>
            <dd className="num">{cost === null || cost === undefined ? "unknown" : fmtMoney(cost, cost < 1 ? 4 : 2)}</dd>
          </div>
          <div>
            <dt>Served by</dt>
            <dd>{served.length ? served.map(([model, n]) => `${model} × ${fmtInt(n)}`).join(", ") : "—"}</dd>
          </div>
        </dl>
        {chain.length > 0 && (
          <div>
            <h3 className="muted" style={{ fontSize: "0.85em", marginBottom: 6 }}>Providers, tried in this order</h3>
            <ol className="issues">
              {chain.map(([name, p]) => (
                <li key={name}>
                  <span><strong>{name}</strong> · {p.model}</span>
                  <span className="muted">
                    {fmtInt(p.api_calls)} calls, {fmtInt(p.cache_hits)} cached
                    {p.disabled ? ` · stopped: ${p.disabled}` : ""}
                  </span>
                </li>
              ))}
            </ol>
          </div>
        )}
        {issues.length > 0 && (
          <details>
            <summary>{issues.length} issue{issues.length === 1 ? "" : "s"} reported</summary>
            <ul className="issues">
              {issues.map((raw, i) => {
                const { time, text } = parseIssue(raw);
                return (
                  <li key={i}>
                    <span className="muted num">{time === null ? "—" : fmtDateTime(time)}</span>
                    <span>{text}</span>
                  </li>
                );
              })}
            </ul>
          </details>
        )}
      </div>
    </Card>
  );
}
