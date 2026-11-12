"""The scorekeeper: grades every research prediction once its horizon has passed.

A prediction's result is the asset's move from the price when it was made to the price when
its horizon ended, signed by its direction (a short that fell 5% scores +5%). It counts as a hit
when that beats a round trip's cost. Open predictions are shown marked to the latest price but
are not counted. Results are grouped by conviction, so you can see whether "8/10" calls
really win more than "5/10" ones.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Callable

import requests

from sandbox.research.journal import predictions

BINANCE_SPOT = "https://data-api.binance.vision/api/v3"
ROUND_TRIP_COST = 0.003  # fees and slippage in and out, as a fraction
BUCKETS = ((1, 4), (5, 6), (7, 8), (9, 10))


def binance_price_at(symbol: str, time_ms: int, session=None) -> float | None:
    """The open of `symbol`'s first hourly bar at or after `time_ms` (None if there is none yet)."""
    session = session or requests
    r = session.get(f"{BINANCE_SPOT}/klines", params={"symbol": symbol, "interval": "1h", "startTime": time_ms,
                                                       "limit": 1}, timeout=20)
    r.raise_for_status()
    rows = r.json()
    return float(rows[0][1]) if rows else None


def score(entries: list[dict], *, now_ms: int, price_at: Callable[[str, int], float | None],
          latest: Callable[[str], float | None], known: dict[str, dict] | None = None) -> dict:
    """The scorecard. `known` holds already-graded predictions by id, so their prices aren't fetched again."""
    known = known or {}
    rows = []
    for p in predictions(entries):
        sign = 1 if p["direction"] == "long" else -1
        row = {k: p[k] for k in ("id", "made", "expires", "asset", "direction", "conviction", "horizon_days",
                                 "catalyst", "invalidation")}
        row["price"] = p.get("price")
        if p["id"] in known and known[p["id"]].get("status") == "scored":
            rows.append(known[p["id"]])
            continue
        if not row["price"]:
            row.update(status="no price")
        elif now_ms >= p["expires"]:
            exit_price = price_at(p["asset"], p["expires"])
            if exit_price is None:
                row.update(status="awaiting price")
            else:
                ret = sign * (exit_price / row["price"] - 1)
                row.update(status="scored", exit_price=exit_price, result=ret, hit=ret > ROUND_TRIP_COST)
        else:
            now_price = latest(p["asset"])
            row.update(status="open", result_so_far=None if now_price is None else sign * (now_price / row["price"] - 1))
        rows.append(row)
    scored = [r for r in rows if r["status"] == "scored"]

    def stats(group: list[dict]) -> dict:
        n = len(group)
        return {"n": n, "hit_rate": sum(r["hit"] for r in group) / n if n else None,
                "avg_result": sum(r["result"] for r in group) / n if n else None}

    by_conviction = {f"{lo}-{hi}": stats([r for r in scored if lo <= r["conviction"] <= hi]) for lo, hi in BUCKETS}
    return {
        "updated": now_ms,
        "runs": len(entries),
        "predictions": len(rows),
        "overall": stats(scored),
        "by_conviction": by_conviction,
        "by_direction": {d: stats([r for r in scored if r["direction"] == d]) for d in ("long", "short")},
        "rows": sorted(rows, key=lambda r: -r["made"]),
        # The latest runs for the dashboard: what the analyst thought, read and failed to read.
        "recent_runs": [
            {k: e.get(k) for k in ("time", "provider", "model", "regime", "market_view", "watchlist", "fear_greed",
                                   "sources", "source_errors", "error", "issues")}
            | {"n_predictions": len(e.get("predictions") or [])}
            | ({"briefing": e.get("briefing")} if i == 0 else {})
            for i, e in enumerate(sorted(entries, key=lambda e: -e["time"])[:12])
        ],
    }


def update_scorecard(entries: list[dict], path: str | os.PathLike, *, session=None,
                     now_ms: int | None = None) -> dict:
    """Score against Binance prices and write the scorecard (atomically). Returns it."""
    path = Path(path)
    known = {}
    if path.exists():
        try:
            known = {r["id"]: r for r in json.loads(path.read_text()).get("rows", [])}
        except (ValueError, KeyError, TypeError):
            known = {}
    session = session or requests.Session()
    latest_cache: dict[str, float | None] = {}

    def stock_close_at(symbol: str, t: int) -> float | None:
        """The last daily close on or before the day `t` falls in (None until that day has closed)."""
        from sandbox.data import fetch_daily

        bars = [b for b in fetch_daily(symbol, t - 10 * 86_400_000, t + 86_400_000) if b.open_time <= t]
        return bars[-1].close if bars else None

    def latest(symbol: str) -> float | None:
        if symbol not in latest_cache:
            try:
                if not symbol.endswith("USDT"):
                    from sandbox.manual.trades import live_price

                    latest_cache[symbol] = live_price(symbol)["price"]
                    return latest_cache[symbol]
                r = session.get(f"{BINANCE_SPOT}/ticker/price", params={"symbol": symbol}, timeout=20)
                r.raise_for_status()
                latest_cache[symbol] = float(r.json()["price"])
            except (requests.RequestException, RuntimeError, ValueError, KeyError):
                latest_cache[symbol] = None
        return latest_cache[symbol]

    def price_at(symbol: str, t: int) -> float | None:
        try:
            if not symbol.endswith("USDT"):
                return stock_close_at(symbol, t)
            return binance_price_at(symbol, t, session)
        except (requests.RequestException, RuntimeError, ValueError, IndexError):  # incl. TiingoError
            return None

    card = score(entries, now_ms=now_ms if now_ms is not None else int(time.time() * 1000),
                 price_at=price_at, latest=latest, known=known)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(card, allow_nan=False))
    os.replace(tmp, path)
    return card
