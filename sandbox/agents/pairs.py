"""Pairs trading (statistical arbitrage) of altcoins against the anchor (Bitcoin)."""
from __future__ import annotations

import math
from statistics import fmean, pstdev

from sandbox.agents.indicators import check_window, recent_daily_closes
from sandbox.portfolio.base import Context
from sandbox.portfolio.leverage import LeveragedStrategy
from sandbox.research import liquid_symbols


def hedge_ratio(asset: list[float], anchor: list[float]) -> float | None:
    """Beta of the asset's daily log returns on the anchor's (None if the anchor didn't move)."""
    ra = [math.log(b / a) for a, b in zip(asset, asset[1:])]
    rb = [math.log(b / a) for a, b in zip(anchor, anchor[1:])]
    mb, ma = fmean(rb), fmean(ra)
    var = sum((x - mb) ** 2 for x in rb)
    if var <= 0:
        return None
    return sum((x - mb) * (y - ma) for x, y in zip(rb, ra)) / var


def spread_zscore(asset: list[float], anchor: list[float], beta: float) -> float | None:
    """How stretched today's spread log(asset) - beta x log(anchor) is versus its window, in stdevs."""
    spread = [math.log(a) - beta * math.log(b) for a, b in zip(asset, anchor)]
    sd = pstdev(spread)
    return (spread[-1] - fmean(spread)) / sd if sd > 0 else None


class PairsTrading(LeveragedStrategy):
    """Trades each of the `n_pairs` most traded others against the anchor (first symbol, e.g. BTC).

    For each pair, over the last `lookback_days`: the hedge ratio beta (how much the coin moves
    per 1% move of the anchor) and the z-score of the spread log(coin) - beta x log(anchor).
    When the spread is stretched (|z| > `entry_z`) it bets on it closing: z high means the coin
    is expensive versus the anchor, so short the coin and long beta x as much anchor (and the
    reverse when z is low). It exits when |z| < `exit_z`, or cuts the trade when |z| > `stop_z`
    (the relationship may have broken). Each pair gets max_leverage / n_pairs of gross
    exposure, and anchor legs net out. Mostly market-neutral: it bets on relative moves, not on
    the market's direction. Keyword arguments go to LeveragedStrategy.
    """

    def __init__(self, lookback_days: int = 60, entry_z: float = 2.0, exit_z: float = 0.5, stop_z: float = 4.0,
                 n_pairs: int = 5, **kwargs):
        check_window(lookback_days, minimum=10, label="lookback_days")
        check_window(n_pairs, label="n_pairs")
        if not (0 <= exit_z < entry_z < stop_z):
            raise ValueError("need 0 <= exit_z < entry_z < stop_z")
        super().__init__(**kwargs)
        self.lookback_days = lookback_days
        self.entry_z = entry_z
        self.exit_z = exit_z
        self.stop_z = stop_z
        self.n_pairs = n_pairs
        self.reset()

    def reset(self) -> None:
        self._side: dict[str, int] = {}  # coin -> +1 (long coin, short anchor) or -1
        self.stops = 0
        self.trades = 0

    def target_exposures(self, ctx: Context) -> dict[str, float] | None:
        market, per_day = ctx.market, ctx.bars_per_day
        anchor = market.symbols[0]
        tradable = self.tradable(market)
        if anchor not in tradable:
            self._side.clear()
            return {}
        a = recent_daily_closes(market, anchor, per_day, self.lookback_days + 1)
        if len(a) <= self.lookback_days:
            return None
        coins = [s for s in liquid_symbols(market, per_day, len(market.symbols))[1:] if s in tradable]
        held = [s for s in self._side if s in tradable]
        pairs = list(dict.fromkeys([*held, *coins]))[:max(self.n_pairs, len(held))]
        self._side = {s: v for s, v in self._side.items() if s in pairs}
        share = self.max_leverage / self.n_pairs
        out: dict[str, float] = {}
        notes: list[str] = []
        for coin in pairs:
            c = recent_daily_closes(market, coin, per_day, self.lookback_days + 1)
            if len(c) <= self.lookback_days:
                continue
            beta = hedge_ratio(c, a)
            z = spread_zscore(c, a, beta) if beta is not None else None
            if z is None or beta <= 0:
                self._side.pop(coin, None)
                continue
            side = self._side.get(coin, 0)
            label = f"{coin.removesuffix('USDT')}/{anchor.removesuffix('USDT')} gap z={z:+.2f} (beta {beta:.2f})"
            if side and (abs(z) < self.exit_z or abs(z) > self.stop_z):
                self.stops += abs(z) > self.stop_z
                notes.append(f"{label}: {'stopped out, the relationship may have broken' if abs(z) > self.stop_z else 'gap closed, exiting'}")
                side = 0
            elif not side and self.entry_z < abs(z) < self.stop_z:
                side = -1 if z > 0 else 1
                self.trades += 1
                notes.append(f"{label}: stretched, {'short the coin / long the anchor' if side < 0 else 'long the coin / short the anchor'}")
            elif side:
                notes.append(f"{label}: holding")
            if side:
                self._side[coin] = side
                coin_x = side * share / (1 + beta)
                out[coin] = out.get(coin, 0.0) + coin_x
                out[anchor] = out.get(anchor, 0.0) - coin_x * beta
            else:
                self._side.pop(coin, None)
        self.why = (f"Pairs against {anchor.removesuffix('USDT')} (enter beyond {self.entry_z:g} standard deviations, "
                    f"exit within {self.exit_z:g}): " + ("; ".join(notes) if notes else "no gap stretched enough") + ".")
        return out

    def summary(self) -> dict:
        return {**super().summary(), "pair_trades": self.trades, "stopped_out": self.stops,
                "open_pairs": {s: ("long coin / short anchor" if v > 0 else "short coin / long anchor")
                               for s, v in self._side.items()}}
