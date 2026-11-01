import type { ReactNode } from "react";

interface Props {
  title: ReactNode;
  sub?: ReactNode;
  actions?: ReactNode;
  /** Body without side padding, for tables that run edge to edge. */
  flush?: boolean;
  children: ReactNode;
  id?: string;
}

export function Card({ title, sub, actions, flush, children, id }: Props) {
  const headingId = id ? `${id}-title` : undefined;
  return (
    <section className="card" aria-labelledby={headingId} id={id}>
      <div className="card-head">
        <div>
          <h2 id={headingId}>{title}</h2>
          {sub && <p className="card-sub">{sub}</p>}
        </div>
        {actions}
      </div>
      <div className={flush ? "card-body flush" : "card-body"}>{children}</div>
    </section>
  );
}
