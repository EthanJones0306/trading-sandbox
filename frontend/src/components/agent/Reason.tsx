import { useState } from "react";
import { orderTone, parseReason } from "../../lib/reason";

const ALWAYS = new Set(["Targets", "Dropped"]);
const FIRST = 3;
const LISTS = new Set(["Analyst calls in force", "Dropped"]); // two of these are still a list, not a sentence

/** An agent's reason as a headline plus labelled sections, one line per asset or idea. Long reasons
 * (a swarm's specialists) show the first sections and the targets, with the rest a click away. */
export function Reason({ reason }: { reason: string | null | undefined }) {
  const [all, setAll] = useState(false);
  const { headline, sections } = parseReason(reason);
  if (!headline && sections.length === 0) return <p className="muted">No reason recorded.</p>;
  const collapsible = sections.length > FIRST + 1;
  const visible = all || !collapsible ? sections : sections.filter((s, i) => i < FIRST || ALWAYS.has(s.label ?? ""));
  const hidden = sections.length - visible.length;
  return (
    <div className="reason">
      {headline && <p className="reason-headline">{headline}</p>}
      {visible.length > 0 && (
        <dl className="reason-sections">
          {visible.map((s, i) => (
            <div className="reason-section" key={`${s.label ?? ""}-${i}`}>
              {s.label && <dt>{s.label}</dt>}
              <dd>
                {s.items.length > 2 || (s.items.length === 2 && LISTS.has(s.label ?? "")) ? (
                  <ul>{s.items.map((item, j) => <li key={j}>{item}</li>)}</ul>
                ) : (
                  s.items.join("; ")
                )}
              </dd>
            </div>
          ))}
        </dl>
      )}
      {collapsible && (
        <button type="button" className="link-btn small" aria-expanded={all} onClick={() => setAll(!all)}>
          {all ? "Show less" : `Show ${hidden} more section${hidden === 1 ? "" : "s"}`}
        </button>
      )}
    </div>
  );
}

/** The orders a decision placed, as chips coloured by direction. */
export function Orders({ orders }: { orders: string[] }) {
  return (
    <ul className="order-chips" aria-label="Orders">
      {orders.map((o, i) => (
        <li key={i} className={`order-chip order-${orderTone(o)}`}>{o}</li>
      ))}
    </ul>
  );
}
