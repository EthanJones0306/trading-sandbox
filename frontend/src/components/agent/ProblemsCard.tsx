import { TriangleAlert } from "lucide-react";
import type { Rejection } from "../../api";
import { fmtDateTime, fmtInt } from "../../lib/format";
import { Card } from "../Card";
import { fmtSetting } from "./values";

function orderText(order: Rejection["order"]): string {
  const { type, ...fields } = order;
  const parts = Object.entries(fields)
    .filter(([, v]) => v !== null && v !== undefined)
    .map(([k, v]) => `${k}=${fmtSetting(k, v)}`);
  return [type ?? "order", ...parts].join(" · ");
}

/** Rejected orders and engine errors: shown only when the agent had any. */
export function ProblemsCard({ rejections, total, errors }: { rejections: Rejection[]; total: number; errors: string[] }) {
  if (!total && !errors.length) return null;
  return (
    <Card
      id="problems"
      title={<span style={{ display: "inline-flex", alignItems: "center", gap: 8 }}><TriangleAlert size={16} color="var(--status-warning)" aria-hidden="true" />Rejections and errors</span>}
      sub={`${fmtInt(total)} rejected order${total === 1 ? "" : "s"}${rejections.length < total ? ` (first ${fmtInt(rejections.length)} shown)` : ""} · ${errors.length} error${errors.length === 1 ? "" : "s"}`}
      flush={total > 0}
    >
      {errors.length > 0 && (
        <div className={total > 0 ? "card-body" : undefined}>
          <ul className="error-list">{errors.map((e, i) => <li key={i}>{e}</li>)}</ul>
        </div>
      )}
      {total > 0 && (
        <div className="table-scroll" tabIndex={0} role="region" aria-label="Rejected orders" style={{ maxHeight: 420 }}>
          <table>
            <thead>
              <tr>
                <th scope="col" className="left">Time</th>
                <th scope="col" className="left">Reason</th>
                <th scope="col" className="left">Order</th>
              </tr>
            </thead>
            <tbody>
              {rejections.map((r, i) => (
                <tr key={i}>
                  <td className="left num">{fmtDateTime(r.time)}</td>
                  <td className="left wrap">{r.reason}</td>
                  <td className="left">{orderText(r.order)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}
