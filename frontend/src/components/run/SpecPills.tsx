import { X } from "lucide-react";
import { useEffect, useState } from "react";
import { api, type StrategyOverview } from "../../api";

/** Agent spec pills; clicking one shows what that strategy does, with its settings explained. */
export function SpecPills({ groups }: { groups: { label?: string; specs: string[] }[] }) {
  const [open, setOpen] = useState<string | null>(null);
  return (
    <div className="stack">
      {groups.map((g, gi) => (
        <div key={gi}>
          {g.label && <div className="eyebrow">{g.label}</div>}
          <div className="code-list">
            {g.specs.map((spec, i) => (
              <button
                key={`${spec}-${i}`}
                type="button"
                className={`spec-pill${open === spec ? " active" : ""}`}
                aria-expanded={open === spec}
                aria-controls="spec-overview"
                title="What is this strategy?"
                onClick={() => setOpen(open === spec ? null : spec)}
              >
                {spec}
              </button>
            ))}
          </div>
        </div>
      ))}
      {open ? <Overview spec={open} onClose={() => setOpen(null)} /> : <p className="muted small">Click a strategy to see what it does.</p>}
    </div>
  );
}

function Overview({ spec, onClose }: { spec: string; onClose: () => void }) {
  const [state, setState] = useState<{ spec: string; data?: StrategyOverview; error?: string } | null>(null);
  useEffect(() => {
    let live = true;
    api.explain(spec).then(
      (data) => live && setState({ spec, data }),
      (e: unknown) => live && setState({ spec, error: e instanceof Error ? e.message : String(e) }),
    );
    return () => {
      live = false;
    };
  }, [spec]);
  const current = state?.spec === spec ? state : null;
  const o = current?.data;
  return (
    <section id="spec-overview" className="spec-overview" aria-live="polite">
      <header>
        <div>
          <h3>{o ? o.title : current?.error ? "Couldn't load this strategy" : "Loading…"}</h3>
          <code>{spec}</code>
        </div>
        <button type="button" className="icon-btn" onClick={onClose} aria-label="Close strategy overview">
          <X size={16} aria-hidden="true" />
        </button>
      </header>
      {current?.error && <p className="muted">{current.error}</p>}
      {o && (
        <>
          <p className="spec-rule">{o.rule}</p>
          <p>{o.idea}</p>
          <dl className="spec-facts">
            <div><dt>Tends to work</dt><dd>{o.works}</dd></div>
            <div><dt>Tends to struggle</dt><dd>{o.struggles}</dd></div>
          </dl>
          {o.settings.length > 0 && (
            <div>
              <div className="eyebrow">Settings in this spec</div>
              <ul className="spec-settings">
                {o.settings.map((s) => (
                  <li key={s.name}><code>{s.name}={s.value}</code>{s.help && <span> {s.help}</span>}</li>
                ))}
              </ul>
            </div>
          )}
        </>
      )}
    </section>
  );
}
