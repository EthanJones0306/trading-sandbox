// Turns an agent's one-paragraph reason into a headline and labelled sections. Pure functions.
//
// Reasons are written as sentences like "New allocation. Shares: A 50%, B 30%. DualMomentum: ...
// Targets: SPY 12%, cash 25%." A new section starts after a full stop at a short "Label: "
// (one to four words, e.g. "Targets", "AI allocator (openai/gpt-oss-120b)", "Analyst calls in
// force"). Inside a section, "; " separates one item per asset or idea.

export interface ReasonSection {
  label: string | null;
  items: string[];
}

export interface ParsedReason {
  headline: string | null;
  sections: ReasonSection[];
}

const LABEL = /^([A-Z][^\s:]*(?: [^\s:]+){0,3}): (.+)$/s;
const BREAK = /(?<=\.)\s+(?=[A-Z][^\s:]*(?: [^\s:]+){0,3}: )/;

function items(body: string): string[] {
  return body
    .split(/;\s+/)
    .map((s) => s.trim().replace(/[.;]$/, ""))
    .filter(Boolean);
}

export function parseReason(reason: string | null | undefined): ParsedReason {
  const text = (reason ?? "").trim();
  if (!text) return { headline: null, sections: [] };
  const chunks = text.split(/\n+/).flatMap((line) => line.split(BREAK)).map((c) => c.trim()).filter(Boolean);
  let headline: string | null = null;
  const sections: ReasonSection[] = [];
  chunks.forEach((chunk, i) => {
    const m = LABEL.exec(chunk);
    if (m) sections.push({ label: m[1] ?? null, items: items(m[2] ?? "") });
    else if (i === 0) headline = chunk;
    else sections.push({ label: null, items: items(chunk) });
  });
  return { headline, sections };
}

/** A one-line summary for tight spaces: the headline, else the first section. */
export function reasonSummary(reason: string | null | undefined, max = 90): string {
  const { headline, sections } = parseReason(reason);
  const first = sections[0];
  const text = headline ?? (first ? `${first.label ? `${first.label}: ` : ""}${first.items.join("; ")}` : "");
  return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}

/** How an order reads at a glance: buying or going long, selling or going short, or neither. */
export function orderTone(order: string): "buy" | "sell" | "neutral" {
  const o = order.toLowerCase();
  if (o.startsWith("buy") || o.startsWith("open long")) return "buy";
  if (o.startsWith("sell") || o.startsWith("open short")) return "sell";
  return "neutral";
}
