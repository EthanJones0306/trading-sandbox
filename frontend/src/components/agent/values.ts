import { fmtDate, fmtInt, fmtNum, fmtPct } from "../../lib/format";

const PCT_KEY = /(^|_)(drawdown|vol|rate|return)(_|$)|target_vol|last_vol/;

/** "max_annual_turnover" -> "Max annual turnover" */
export const humanize = (key: string) => {
  const text = key.replace(/_/g, " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
};

/** A settings/overlay value for display; keys hint at units (fractions as %, *_times as dates). */
export function fmtSetting(key: string, value: unknown): string {
  if (value === null || value === undefined) return "none";
  if (typeof value === "boolean") return value ? "yes" : "no";
  if (typeof value === "number") {
    if (PCT_KEY.test(key)) return fmtPct(value, { sign: false });
    return Number.isInteger(value) ? fmtInt(value) : fmtNum(value, Math.abs(value) < 10 ? 3 : 2);
  }
  if (Array.isArray(value)) {
    if (!value.length) return "none";
    if (key.endsWith("_times") && value.every((v) => typeof v === "number")) return value.map((v) => fmtDate(v as number)).join(", ");
    return value.map((v) => fmtSetting(key, v)).join(", ");
  }
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}
