// Display formatting. Every function takes possibly-missing values and returns "—" for them.

export const MISSING = "—";
const MINUS = "−";
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

type Num = number | null | undefined;

const isNum = (x: Num): x is number => typeof x === "number" && Number.isFinite(x);

function grouped(x: number, digits: number): string {
  return Math.abs(x).toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

/** A fraction as a percentage, signed by default: 0.472 -> "+47.2%", -0.05 -> "−5.0%". */
export function fmtPct(x: Num, { digits = 1, sign = true }: { digits?: number; sign?: boolean } = {}): string {
  if (!isNum(x)) return MISSING;
  const pct = x * 100;
  const text = `${grouped(pct, digits)}%`;
  if (Number(pct.toFixed(digits)) === 0) return `${grouped(0, digits)}%`;
  if (pct < 0) return MINUS + text;
  return sign ? `+${text}` : text;
}

/** A drawdown (positive fraction of loss) as a negative percentage: 0.25 -> "−25.0%". */
export function fmtDrawdown(x: Num, digits = 1): string {
  if (!isNum(x)) return MISSING;
  return fmtPct(-Math.abs(x), { digits });
}

export function fmtMoney(x: Num, digits = 2): string {
  if (!isNum(x)) return MISSING;
  const text = `$${grouped(x, digits)}`;
  return x < 0 && Number(x.toFixed(digits)) !== 0 ? MINUS + text : text;
}

/** Money with an explicit sign, for profit and loss. */
export function fmtSignedMoney(x: Num, digits = 2): string {
  if (!isNum(x)) return MISSING;
  if (Number(x.toFixed(digits)) === 0) return fmtMoney(0, digits);
  return x > 0 ? `+${fmtMoney(x, digits)}` : fmtMoney(x, digits);
}

export function fmtNum(x: Num, digits = 2): string {
  if (!isNum(x)) return MISSING;
  const text = grouped(x, digits);
  return x < 0 && Number(x.toFixed(digits)) !== 0 ? MINUS + text : text;
}

export function fmtInt(x: Num): string {
  return fmtNum(x, 0);
}

/** Up to `digits` decimals, trailing zeros dropped: quantities and prices of any size. */
export function fmtDecimal(x: Num, digits = 6): string {
  if (!isNum(x)) return MISSING;
  const text = Math.abs(x).toLocaleString("en-US", { maximumFractionDigits: digits });
  return x < 0 && text !== "0" ? MINUS + text : text;
}

/** 1,284 / 12.9K / 4.2M */
export function fmtCompact(x: Num): string {
  if (!isNum(x)) return MISSING;
  const abs = Math.abs(x);
  const sign = x < 0 ? MINUS : "";
  if (abs < 10_000) return sign + grouped(abs, 0);
  if (abs < 1e6) return `${sign}${trim(abs / 1e3)}K`;
  if (abs < 1e9) return `${sign}${trim(abs / 1e6)}M`;
  return `${sign}${trim(abs / 1e9)}B`;
}

const trim = (x: number) => (x >= 100 ? x.toFixed(0) : x.toFixed(1).replace(/\.0$/, ""));

export function fmtBytes(bytes: Num): string {
  if (!isNum(bytes)) return MISSING;
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
}

function utc(ms: number) {
  const d = new Date(ms);
  return {
    day: d.getUTCDate(),
    month: MONTHS[d.getUTCMonth()] ?? "",
    year: d.getUTCFullYear(),
    time: `${String(d.getUTCHours()).padStart(2, "0")}:${String(d.getUTCMinutes()).padStart(2, "0")}`,
  };
}

/** "12 Mar 2026" (UTC). */
export function fmtDate(ms: Num): string {
  if (!isNum(ms)) return MISSING;
  const { day, month, year } = utc(ms);
  return `${day} ${month} ${year}`;
}

/** "12 Mar 2026, 14:00" (UTC). */
export function fmtDateTime(ms: Num): string {
  if (!isNum(ms)) return MISSING;
  return `${fmtDate(ms)}, ${utc(ms).time}`;
}

/** "Mar 2026": axis ticks. */
export function fmtMonth(ms: Num): string {
  if (!isNum(ms)) return MISSING;
  const { month, year } = utc(ms);
  return `${month} ${year}`;
}

/** An ISO timestamp from the API ("2026-11-01T07:33:09Z") as a UTC date and time. */
export function fmtIso(iso: string | null | undefined): string {
  if (!iso) return MISSING;
  const ms = Date.parse(iso);
  return Number.isNaN(ms) ? iso : fmtDateTime(ms);
}

export function fmtPeriod(start: Num, end: Num): string {
  if (!isNum(start) || !isNum(end)) return MISSING;
  return `${fmtDate(start)} – ${fmtDate(end)}`;
}

/** Whole days between two times, e.g. "668 days". */
export function fmtDays(start: Num, end: Num): string {
  if (!isNum(start) || !isNum(end)) return MISSING;
  const days = Math.round((end - start) / 86_400_000);
  return `${days.toLocaleString("en-US")} ${days === 1 ? "day" : "days"}`;
}

/** Engine issue strings start with a bar time: "1707436800000: weights summed to …". */
export function parseIssue(issue: string): { time: number | null; text: string } {
  const match = /^(\d{12,14}):\s*(.*)$/s.exec(issue);
  if (!match) return { time: null, text: issue };
  return { time: Number(match[1]), text: match[2] ?? "" };
}

/** Sign of a value as a tone for text: "up" | "down" | "flat" (missing is flat). */
export function tone(x: Num): "up" | "down" | "flat" {
  if (!isNum(x) || x === 0) return "flat";
  return x > 0 ? "up" : "down";
}

/** Axis tick labels for a time span: "12 Mar" for spans under ~5 months, else "Mar 2026". */
export function axisDateFormat(start: number, end: number): (ms: number) => string {
  if (end - start < 150 * 86_400_000) {
    return (ms) => {
      const { day, month } = utc(ms);
      return `${day} ${month}`;
    };
  }
  return fmtMonth;
}

/** A difference between two fractions in percentage points, signed: 0.64 -> "+64.0 pts". */
export function fmtPts(x: Num, digits = 1): string {
  if (!isNum(x)) return MISSING;
  const text = `${grouped(x * 100, digits)} pts`;
  if (Number((x * 100).toFixed(digits)) === 0) return text;
  return (x < 0 ? MINUS : "+") + text;
}

/** How a run's benchmark is described: holding one symbol (e.g. SPY) or all symbols equally. */
export function benchmarkLabel(symbol: string | null | undefined): string {
  return symbol ? `Hold ${symbol}` : "Equal-weight hold";
}

/** A symbol list, shortened for wide universes: "BTCUSDT, ETHUSDT, … +40 more". */
export function fmtSymbols(symbols: string[] | null | undefined, max = 6): string {
  if (!symbols?.length) return "—";
  if (symbols.length <= max) return symbols.join(", ");
  return `${symbols.slice(0, max).join(", ")} … +${symbols.length - max} more`;
}
