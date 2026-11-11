"""Backtest of the volatility model against Polymarket's own prices on resolved daily markets.

For every resolved daily "above" and "hit" market (Bitcoin, Ethereum), at a fixed time before it
resolves, using only data available then:
  * the market's YES price (its last trade at or before that time, from Polymarket's history)
  * the model's probability (Binance price and volatility up to that time)
then the outcome Polymarket actually paid. It reports which was better calibrated (Brier score,
on "contested" markets the crowd hadn't already decided, priced 3-97%), and the profit of paper
bets placed when the model's edge beat Polymarket's taker fee plus a spread.
"""
from __future__ import annotations

import bisect
import math
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from statistics import fmean
from typing import Sequence

from sandbox.polymarket.markets import FEE_RATE, Client, PriceMarket, daily_markets, days_between, fee_per_share
from sandbox.polymarket.model import brier, log_loss, market_probability, realized_vol

H = 3_600_000


class Prices:
    """Hourly Binance bars of the coins, for spot, volatility and highs/lows up to a time."""

    def __init__(self, bars: dict[str, list]):
        self.bars = bars  # symbol -> candles, oldest first
        self.times = {s: [c.open_time for c in b] for s, b in bars.items()}

    def _upto(self, symbol: str, t: int) -> int:
        """Index just past the last bar that closed at or before t."""
        return bisect.bisect_right(self.times[symbol], t - H)

    def spot(self, symbol: str, t: int) -> float | None:
        i = self._upto(symbol, t)
        if i == 0 or t - (self.times[symbol][i - 1] + H) > 2 * H:
            return None
        return self.bars[symbol][i - 1].close

    def vol(self, symbol: str, t: int, days: float) -> float | None:
        i = self._upto(symbol, t)
        n = int(days * 24)
        if i < n + 1:
            return None
        return realized_vol([c.close for c in self.bars[symbol][i - n - 1:i]], 24 * 365)

    def touched(self, symbol: str, start: int, t: int, direction: str, strike: float) -> bool:
        lo, hi = bisect.bisect_left(self.times[symbol], start), self._upto(symbol, t)
        window = self.bars[symbol][lo:hi]
        if direction == "up":
            return any(c.high >= strike for c in window)
        return any(c.low <= strike for c in window)


def decision_time(m: PriceMarket, hours_before_above: float, hours_into_hit: float) -> int:
    if m.kind == "above":
        return m.window_end - int(hours_before_above * H)
    return m.window_start + int(hours_into_hit * H)


def price_at(history: Sequence[tuple[int, float]], t: int, max_age_h: float = 1) -> float | None:
    times = [p[0] for p in history]
    i = bisect.bisect_right(times, t)
    if i == 0 or t - history[i - 1][0] > max_age_h * H:
        return None
    return history[i - 1][1]


def bet(p_model: float, p_market: float, *, half_spread: float, min_edge: float, fee_rate: float = FEE_RATE,
        stake: float = 100.0, yes_price: float | None = None, no_price: float | None = None) -> dict | None:
    """The better of buying YES or NO, paying the taker fee, if its expected return per dollar is at
    least `min_edge`; None otherwise. Prices are the market price plus `half_spread` unless the real
    asks are given (`yes_price`, `no_price`)."""
    best = None
    yes = yes_price if yes_price is not None else p_market + half_spread
    no = no_price if no_price is not None else 1 - p_market + half_spread
    for side, p_true, price in (("yes", p_model, yes), ("no", 1 - p_model, no)):
        if not 0.03 <= price <= 0.97:
            continue  # near-certain prices: the fee and the spread swamp any edge
        cost = price + fee_per_share(price, fee_rate)
        ev = p_true / cost - 1
        if ev >= min_edge and (best is None or ev > best["expected_return"]):
            shares = stake / cost
            best = {"side": side, "price": price, "shares": shares, "fee": shares * fee_per_share(price, fee_rate),
                    "stake": stake, "expected_return": ev}
    return best


def run(client: Client, prices: Prices, start: date, end: date, *, coins: Sequence[str] = ("bitcoin", "ethereum"),
        vol_days: float = 7, vol_mults: Sequence[float] = (1.0,), hours_before_above: float = 24,
        hours_into_hit: float = 2, half_spread: float = 0.01, min_edge: float = 0.05, workers: int = 8,
        log=print) -> dict:
    """Score the model against the market on every resolved daily market between `start` and `end` (ET days)."""
    days = days_between(start, end)
    with ThreadPoolExecutor(workers) as pool:
        markets = [m for ms in pool.map(lambda d: daily_markets(client, d, coins), days) for m in ms]
    markets = [m for m in markets if m.outcome is not None and m.symbol in prices.bars]
    log(f"polymarket backtest: {len(markets)} resolved markets over {len(days)} days; fetching price histories")
    def fetch(m: PriceMarket) -> list | None:
        try:
            return client.history(m.yes_token, True, m.window_start - 7 * 24 * H, m.window_end)
        except Exception:  # a network failure skips this market (it is counted), never the run
            return None

    with ThreadPoolExecutor(workers) as pool:
        histories = list(pool.map(fetch, markets))
    failed = sum(1 for h in histories if h is None)
    if failed:
        log(f"  {failed} price histories could not be fetched; those markets are left out (re-run to retry)")
    histories = [h or [] for h in histories]

    results = {}
    for mult in vol_mults:
        rows = []
        for m, hist in zip(markets, histories):
            t = decision_time(m, hours_before_above, hours_into_hit)
            p_mkt = price_at(hist, t)
            spot, sigma = prices.spot(m.symbol, t), prices.vol(m.symbol, t, vol_days)
            if p_mkt is None or spot is None or not sigma:
                continue
            touched = m.kind == "hit" and prices.touched(m.symbol, m.window_start, t, m.direction, m.strike)
            p_model = market_probability(m.kind, m.direction, spot, m.strike, sigma * mult, m.window_end - t, touched)
            b = bet(p_model, p_mkt, half_spread=half_spread, min_edge=min_edge)
            pnl = None
            if b is not None:
                won = (m.outcome == 1) == (b["side"] == "yes")
                pnl = (b["shares"] if won else 0.0) - b["stake"]
            rows.append({"id": m.id, "question": m.question, "kind": m.kind, "symbol": m.symbol, "time": t,
                         "outcome": m.outcome, "p_market": p_mkt, "p_model": p_model, "bet": b, "pnl": pnl})
        results[f"{mult:g}"] = summarize(rows)
        results[f"{mult:g}"]["rows"] = rows
        s = results[f"{mult:g}"]["overall"]
        log(f"  vol x{mult:g}: Brier model {s['brier_model']:.4f} vs market {s['brier_market']:.4f} on {s['contested']} "
            f"contested markets; {s['bets']} bets, P&L ${s['pnl']:,.0f} ({s['roi'] * 100 if s['roi'] is not None else 0:+.1f}%)")
    return {"start": str(start), "end": str(end), "coins": list(coins), "markets": len(markets),
            "params": {"vol_days": vol_days, "hours_before_above": hours_before_above, "hours_into_hit": hours_into_hit,
                       "half_spread": half_spread, "min_edge": min_edge, "fee_rate": FEE_RATE},
            "by_vol_mult": results}


def summarize(rows: list[dict]) -> dict:
    def block(rs: list[dict]) -> dict:
        contested = [r for r in rs if 0.03 <= r["p_market"] <= 0.97]
        bets = [r for r in rs if r["bet"]]
        staked = sum(r["bet"]["stake"] for r in bets)
        pnl = sum(r["pnl"] for r in bets)
        return {
            "markets": len(rs), "contested": len(contested),
            "brier_model": brier([r["p_model"] for r in contested], [r["outcome"] for r in contested]),
            "brier_market": brier([r["p_market"] for r in contested], [r["outcome"] for r in contested]),
            "logloss_model": log_loss([r["p_model"] for r in contested], [r["outcome"] for r in contested]),
            "logloss_market": log_loss([r["p_market"] for r in contested], [r["outcome"] for r in contested]),
            "bets": len(bets), "wins": sum(1 for r in bets if r["pnl"] > 0), "staked": staked, "pnl": pnl,
            "roi": pnl / staked if staked else None,
        }

    by_kind = {k: block([r for r in rows if r["kind"] == k]) for k in ("above", "hit")}
    by_month: dict[str, list] = defaultdict(list)
    for r in rows:
        by_month[datetime.fromtimestamp(r["time"] / 1000, tz=timezone.utc).strftime("%Y-%m")].append(r)
    calibration = []
    for lo in (0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9):
        for who in ("model", "market"):
            rs = [r for r in rows if lo <= r[f"p_{who}"] < lo + 0.1 and 0.03 <= r["p_market"] <= 0.97]
            if rs:
                calibration.append({"who": who, "bucket": f"{lo:.1f}-{lo + 0.1:.1f}", "n": len(rs),
                                    "predicted": fmean(r[f"p_{who}"] for r in rs),
                                    "happened": fmean(r["outcome"] for r in rs)})
    return {"overall": block(rows), "by_kind": by_kind,
            "by_month": {k: block(v) for k, v in sorted(by_month.items())}, "calibration": calibration}
