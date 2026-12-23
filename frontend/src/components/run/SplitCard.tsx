import type { Metrics, RunSummary } from "../../api";
import { benchmarkLabel, fmtDate, fmtNum, fmtPct, tone } from "../../lib/format";
import { Card } from "../Card";

/** In-sample vs out-of-sample results, ranked by out-of-sample Sharpe, for runs made with --split. */
export function SplitCard({ run }: { run: RunSummary }) {
  const seg = run.segments;
  if (!seg?.in_sample || !seg.out_of_sample) return null;
  const ins = seg.in_sample;
  const out = seg.out_of_sample;
  const names = run.agents.map((a) => a.name); // the segments are keyed by recorded name
  const labels = new Map(run.agents.map((a) => [a.name, a.label]));
  const sharpe = (n: string) => out.agents[n]?.sharpe ?? -Infinity;
  const ranked = [...names].sort((a, b) => sharpe(b) - sharpe(a));
  const cells = (m: Metrics | null | undefined) => (
    <>
      <td className={`num ${tone(m?.cagr)}`}>{fmtPct(m?.cagr)}</td>
      <td className="num">{fmtNum(m?.sharpe)}</td>
      <td className="num">{fmtPct(m?.max_drawdown, { sign: false })}</td>
    </>
  );
  return (
    <Card
      id="split"
      title="In-sample vs out-of-sample"
      sub={`Settings should be judged on the later period only: ${fmtDate(ins.start_time)} to ${fmtDate(ins.end_time)} versus ${fmtDate(seg.split_time)} to ${fmtDate(out.end_time)}. Ranked by out-of-sample Sharpe.`}
      flush
    >
      <div className="table-scroll" tabIndex={0} role="region" aria-labelledby="split-title">
        <table>
          <thead>
            <tr>
              <th scope="col" className="left sticky-col">Agent</th>
              <th scope="col">Before: per year</th>
              <th scope="col">Sharpe</th>
              <th scope="col">Worst fall</th>
              <th scope="col">After: per year</th>
              <th scope="col">Sharpe</th>
              <th scope="col">Worst fall</th>
            </tr>
          </thead>
          <tbody>
            {ranked.map((n) => (
              <tr key={n}>
                <th scope="row" className="left sticky-col" style={{ fontWeight: "inherit" }}>{labels.get(n) ?? n}</th>
                {cells(ins.agents[n])}
                {cells(out.agents[n])}
              </tr>
            ))}
            <tr className="bench-row">
              <th scope="row" className="left sticky-col">{benchmarkLabel(run.benchmark_symbol)}</th>
              {cells(ins.benchmark)}
              {cells(out.benchmark)}
            </tr>
          </tbody>
        </table>
      </div>
    </Card>
  );
}
