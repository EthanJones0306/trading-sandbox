"""Bitcoin trend switch: hold Bitcoin and the strongest altcoins only while Bitcoin is in an uptrend."""
from __future__ import annotations

import math

from sandbox.agents.indicators import check_window, recent_daily_closes, sma, total_return
from sandbox.portfolio.base import Context, WeightStrategy, name
from sandbox.research import liquid_symbols


class BTCRegime(WeightStrategy):
    """Holds the anchor (first symbol, e.g. BTCUSDT) and up to `top_k` strong others while the
    anchor closes above its `trend_days` daily average; all cash while it is below.

    In an uptrend `anchor_weight` goes to the anchor and the rest is split into `top_k` equal
    slots for others whose `momentum_days` return is positive and that close above their own
    `alt_trend_days` average, strongest first, chosen among the `universe_size` most traded
    symbols (by recent dollar volume). Slots left empty go to the anchor. Altcoins tend to fall
    harder than Bitcoin when it turns down, so this only holds them while Bitcoin is healthy.
    Keyword arguments go to WeightStrategy.
    """

    def __init__(self, trend_days: int = 200, anchor_weight: float = 0.5, top_k: int = 3,
                 momentum_days: int = 30, alt_trend_days: int = 50, universe_size: int = 20, **kwargs):
        for label, n in (("trend_days", trend_days), ("top_k", top_k), ("momentum_days", momentum_days),
                         ("alt_trend_days", alt_trend_days), ("universe_size", universe_size)):
            check_window(n, label=label)
        if not (math.isfinite(anchor_weight) and 0 <= anchor_weight <= 1):
            raise ValueError(f"anchor_weight must be in [0, 1], got {anchor_weight!r}")
        super().__init__(**kwargs)
        self.trend_days = trend_days
        self.anchor_weight = anchor_weight
        self.top_k = top_k
        self.momentum_days = momentum_days
        self.alt_trend_days = alt_trend_days
        self.universe_size = universe_size

    def target_weights(self, ctx: Context) -> dict[str, float] | None:
        market, per_day = ctx.market, ctx.bars_per_day
        anchor = market.symbols[0]
        closes = recent_daily_closes(market, anchor, per_day, self.trend_days)
        average = sma(closes, self.trend_days)
        if average is None:
            return None
        weights = {s: 0.0 for s in market.symbols}
        trend = (f"{name(anchor)} closed at {closes[-1]:,.6g} vs its {self.trend_days}-day average of {average:,.6g}")
        if closes[-1] < average:
            self.why = f"{trend}: downtrend, so all cash."
            return weights
        scores: dict[str, float] = {}
        for symbol in liquid_symbols(market, per_day, self.universe_size)[1:]:
            c = recent_daily_closes(market, symbol, per_day, max(self.momentum_days + 1, self.alt_trend_days))
            momentum, own_avg = total_return(c, self.momentum_days), sma(c, self.alt_trend_days)
            if momentum is not None and own_avg is not None and momentum > 0 and c[-1] > own_avg:
                scores[symbol] = momentum
        picks = sorted(scores, key=lambda s: (-scores[s], market.symbols.index(s)))[:self.top_k]
        slot = (1 - self.anchor_weight) / self.top_k
        for symbol in picks:
            weights[symbol] = slot
        weights[anchor] = 1 - slot * len(picks)
        strong = ", ".join(f"{name(s)} {scores[s]:+.1%}" for s in picks) or "none qualified"
        self.why = (f"{trend}: uptrend. Holding {name(anchor)} plus the strongest others in their own uptrend "
                    f"({self.momentum_days}-day returns): {strong}.")
        return weights
