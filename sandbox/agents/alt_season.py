"""Altcoin-season rotation: hold altcoins while most of them beat Bitcoin, otherwise Bitcoin."""
from __future__ import annotations

import math

from sandbox.agents.indicators import check_window, recent_daily_closes, sma
from sandbox.portfolio.base import Context, WeightStrategy, name
from sandbox.research import liquid_symbols, relative_return


class AltSeason(WeightStrategy):
    """Rotates between the anchor (first symbol, e.g. BTCUSDT) and the others by which is leading.

    Among the `universe_size` most traded symbols, when at least `threshold` of the others
    beat the anchor over `season_days` (an "altcoin season"), holds the `top_k` with the
    strongest return against the anchor over that period, at 1/top_k each (slots without a
    winner go to the anchor). Otherwise holds the anchor. With `trend_days` > 0, holds cash
    while the anchor closes below its `trend_days` daily average. Keyword arguments go to
    WeightStrategy.
    """

    def __init__(self, season_days: int = 90, threshold: float = 0.5, top_k: int = 5, trend_days: int = 200,
                 universe_size: int = 20, **kwargs):
        for label, n in (("season_days", season_days), ("top_k", top_k), ("universe_size", universe_size)):
            check_window(n, label=label)
        check_window(trend_days, minimum=0, label="trend_days")
        if not (math.isfinite(threshold) and 0 < threshold <= 1):
            raise ValueError(f"threshold must be in (0, 1], got {threshold!r}")
        super().__init__(**kwargs)
        self.season_days = season_days
        self.threshold = threshold
        self.top_k = top_k
        self.trend_days = trend_days
        self.universe_size = universe_size

    def target_weights(self, ctx: Context) -> dict[str, float] | None:
        market, per_day = ctx.market, ctx.bars_per_day
        anchor = market.symbols[0]
        weights = {s: 0.0 for s in market.symbols}
        if self.trend_days:
            closes = recent_daily_closes(market, anchor, per_day, self.trend_days)
            average = sma(closes, self.trend_days)
            if average is None:
                return None
            if closes[-1] < average:
                self.why = (f"{name(anchor)} closed at {closes[-1]:,.6g}, below its {self.trend_days}-day average "
                            f"of {average:,.6g}: all cash.")
                return weights
        relative = {}
        for symbol in liquid_symbols(market, per_day, self.universe_size)[1:]:
            r = relative_return(market, symbol, per_day, self.season_days)
            if r is not None:
                relative[symbol] = r
        if not relative:
            if len(recent_daily_closes(market, anchor, per_day, self.season_days + 1)) <= self.season_days:
                return None  # not enough history to judge yet
            weights[anchor] = 1.0
            return weights
        beating = sum(1 for r in relative.values() if r > 0) / len(relative)
        season = f"{beating:.0%} of the other {len(relative)} coins beat {name(anchor)} over {self.season_days} days"
        if beating < self.threshold:
            self.why = f"{season} (below {self.threshold:.0%}): not an altcoin season, holding {name(anchor)}."
            weights[anchor] = 1.0
            return weights
        winners = sorted((s for s, r in relative.items() if r > 0),
                         key=lambda s: (-relative[s], market.symbols.index(s)))[:self.top_k]
        self.why = (f"{season}: altcoin season. Holding the strongest against {name(anchor)}: "
                    + ", ".join(f"{name(s)} {relative[s]:+.1%}" for s in winners) + ".")
        for symbol in winners:
            weights[symbol] = 1.0 / self.top_k
        weights[anchor] = 1.0 - len(winners) / self.top_k
        return weights
