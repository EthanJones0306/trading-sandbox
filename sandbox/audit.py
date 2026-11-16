"""Independent audit of a results file: recompute it from raw prices and the trade ledger.

`python -m sandbox audit results/etf.json` checks a backtest or live result without using any of
the engine's accounting or metrics code, only the stored candles and the result JSON:

1. Metrics: total return, yearly growth (CAGR), volatility, Sharpe and worst fall, recomputed
   from the equity curve with formulas written out here.
2. Ledger: for agents that only buy and sell (no leverage), cash and holdings are rebuilt from
   the fills alone and marked to each bar's close; that must equal the reported equity curve.
3. Fills: each fill's price must be that bar's open moved by the slippage, and its fee the
   traded value times the fee rate.
4. Benchmark: a single-symbol benchmark must equal that symbol's close-to-close return.

Yearly figures here use calendar time (365.25-day years), the engine counts bars, so CAGR,
volatility and Sharpe agree to a fraction of a percent rather than exactly; everything else
must match to rounding.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

from sandbox.types import Candle

YEAR_MS = 365.25 * 86_400_000
TOLERANCE = {  # largest allowed difference per check
    "total_return": 1e-9, "max_drawdown": 1e-9, "cagr": 0.01, "volatility": 0.01, "sharpe": 0.05,
    "equity_vs_ledger_usd": 0.01, "fees_usd": 0.01, "fill_price": 1e-9, "fee_rate": 1e-9, "benchmark": 1e-9,
}
SPOT = ("spot_buy", "spot_sell")


def curve_metrics(curve: Sequence[Sequence[float]]) -> dict[str, float | None]:
    """Headline metrics from (time_ms, equity) points, using calendar time for yearly figures."""
    times, equity = [p[0] for p in curve], [p[1] for p in curve]
    returns = [b / a - 1 for a, b in zip(equity, equity[1:]) if a > 0]
    years = (times[-1] - times[0]) / YEAR_MS
    out: dict[str, float | None] = {"total_return": equity[-1] / equity[0] - 1, "cagr": None, "volatility": None,
                                    "sharpe": None}
    if years > 0 and equity[-1] > 0:
        out["cagr"] = (equity[-1] / equity[0]) ** (1 / years) - 1
    if len(returns) >= 2 and years > 0:
        mean = sum(returns) / len(returns)
        variance = sum((r - mean) ** 2 for r in returns) / (len(returns) - 1)
        per_year = len(returns) / years
        out["volatility"] = math.sqrt(variance * per_year)
        if variance > 1e-24:
            out["sharpe"] = mean / math.sqrt(variance) * math.sqrt(per_year)
    peak, worst = equity[0], 0.0
    for e in equity:
        peak = max(peak, e)
        worst = max(worst, 1 - e / peak)
    out["max_drawdown"] = worst
    return out


def audit(result: Mapping[str, Any], candles: Mapping[str, Sequence[Candle]]) -> dict[str, Any]:
    """Check `result` (a results file's JSON) against `candles` (symbol -> bars covering the run).

    Returns {"agents": [...], "benchmark": {...} | None, "worst": {check: largest difference},
    "failed": [checks beyond TOLERANCE], "ok": bool}.
    """
    bars = {s: {c.open_time: c for c in cs} for s, cs in candles.items()}
    fee_rate = result["cost"]["fee_bps"] / 1e4
    slippage = result["cost"]["slippage_bps"] / 1e4
    worst: dict[str, float] = {}

    def note(check: str, difference: float) -> None:
        worst[check] = max(worst.get(check, 0.0), abs(difference))

    agents = []
    for a in result["agents"]:
        curve, reported = a["equity_curve"], a["metrics"]
        mine = curve_metrics(curve)
        row: dict[str, Any] = {"name": a["name"], "metrics": {}, "ledger": None}
        for key, value in mine.items():
            if value is not None and reported.get(key) is not None:
                row["metrics"][key] = {"reported": reported[key], "recomputed": value}
                # yearly figures of very short runs swing wildly with the day count: compare relatively
                scale = max(1.0, abs(value)) if key in ("cagr", "volatility", "sharpe") else 1.0
                note(key, (reported[key] - value) / scale)
        fills = a.get("fills") or []
        complete = len(fills) == reported.get("n_trades", len(fills))
        if complete and all(f["kind"] in SPOT for f in fills):
            cash, held, fees = float(result["starting_cash"]), {}, 0.0
            by_time: dict[int, list] = {}
            for f in fills:
                by_time.setdefault(f["time"], []).append(f)
            for time, equity in curve[1:]:
                for f in by_time.get(time, ()):
                    sign = 1 if f["kind"] == "spot_buy" else -1
                    cash -= sign * f["quantity"] * f["price"] + f["fee"]
                    held[f["symbol"]] = held.get(f["symbol"], 0.0) + sign * f["quantity"]
                    fees += f["fee"]
                    bar = bars.get(f["symbol"], {}).get(time)
                    if bar is not None:
                        note("fill_price", f["price"] / (bar.open * (1 + sign * slippage)) - 1)
                    if f["quantity"] * f["price"] > 0 and fee_rate > 0:
                        note("fee_rate", f["fee"] / (f["quantity"] * f["price"] * fee_rate) - 1)
                try:
                    value = cash + sum(q * bars[s][time].close for s, q in held.items() if abs(q) > 1e-12)
                except KeyError:
                    continue  # a bar the store no longer has: nothing to mark against
                note("equity_vs_ledger_usd", equity - value)
            note("fees_usd", fees - reported.get("total_fees", fees))
            row["ledger"] = {"fees": fees, "lowest_holding": min(held.values(), default=0.0)}
        agents.append(row)

    benchmark = None
    symbol, bench = result.get("benchmark_symbol"), result.get("benchmark_curve") or []
    if symbol and len(bench) >= 2 and bench[0][0] in bars.get(symbol, {}) and bench[-1][0] in bars[symbol]:
        raw = bars[symbol][bench[-1][0]].close / bars[symbol][bench[0][0]].close - 1
        benchmark = {"symbol": symbol, "reported": bench[-1][1] / bench[0][1] - 1, "recomputed": raw}
        note("benchmark", benchmark["reported"] - raw)
    failed = sorted(k for k, v in worst.items() if v > TOLERANCE[k])
    return {"agents": agents, "benchmark": benchmark, "worst": worst, "failed": failed, "ok": not failed}


def cmd(args) -> int:
    from sandbox.data import CandleStore, load_aligned

    result = json.loads(Path(args.result).read_text())
    interval = (result.get("run") or {}).get("interval") or (result.get("live") or {}).get("interval") or args.interval
    if not interval:
        raise ValueError("this results file doesn't say its bar interval: pass --interval")
    with CandleStore(args.db) as store:
        candles = load_aligned(store, result["symbols"], interval, None, result["end_time"] + 1)
    report = audit(result, candles)
    print(f"Audit of {args.result}: {len(report['agents'])} agents, recomputed from raw prices and the trade ledger\n")
    for a in report["agents"]:
        m = a["metrics"]
        line = ", ".join(f"{k} {m[k]['reported']:+.4f} vs {m[k]['recomputed']:+.4f}" for k in ("total_return", "cagr",
                         "max_drawdown") if k in m)
        ledger = "ledger replayed" if a["ledger"] else "ledger not replayed (leverage, or fills not all stored)"
        print(f"  {a['name'][:44]:44s} {line}; {ledger}")
    if report["benchmark"]:
        b = report["benchmark"]
        print(f"\n  benchmark {b['symbol']}: {b['reported']:+.4%} reported vs {b['recomputed']:+.4%} from raw closes")
    print("\nLargest difference per check (allowed):")
    for key, value in sorted(report["worst"].items()):
        mark = "FAIL" if key in report["failed"] else "ok"
        print(f"  {key:22s} {value:.3e}  ({TOLERANCE[key]:g})  {mark}")
    print("\nResult: " + ("every check passed." if report["ok"] else f"FAILED: {', '.join(report['failed'])}"))
    return 0 if report["ok"] else 1


def add_parser(sub, default_db: str) -> None:
    p = sub.add_parser("audit", help="Recompute a results file from raw prices and its trade ledger")
    p.add_argument("result", help="a results JSON file, e.g. results/etf.json")
    p.add_argument("--db", default=default_db, help=f"candle store the run used (default {default_db})")
    p.add_argument("--interval", default=None, help="bar interval, if the file doesn't record it")
    p.set_defaults(handler=cmd)
