import type { ReactNode } from "react";

interface Props {
  label: string;
  value: ReactNode;
  note?: ReactNode;
  tone?: "up" | "down" | "flat";
}

export function StatTile({ label, value, note, tone }: Props) {
  return (
    <div className="card tile">
      <div className="tile-label">{label}</div>
      <div className={`tile-value${tone && tone !== "flat" ? ` ${tone}` : ""}`}>{value}</div>
      {note && <div className="tile-note">{note}</div>}
    </div>
  );
}
