"""Dual momentum: relative and absolute momentum on daily closes."""
from __future__ import annotations

from sandbox.agents.indicators import check_window, recent_daily_closes, total_return
from sandbox.portfolio.base import Context, WeightStrategy, name


class DualMomentum(WeightStrategy):
    """Rank symbols by their return over the last `lookback_days` daily closes and hold
    the `top_k` best whose return is above 0, each at 1/top_k; the rest stays in cash.

    Ties keep the order of `market.symbols`. Keyword arguments go to WeightStrategy.
    """

    def __init__(self, lookback_days: int = 30, top_k: int = 2, **kwargs):
        check_window(lookback_days, label="lookback_days")
        check_window(top_k, label="top_k")
        super().__init__(**kwargs)
        self.lookback_days = lookback_days
        self.top_k = top_k

    def target_weights(self, ctx: Context) -> dict[str, float] | None:
        returns: dict[str, float] = {}
        for symbol in ctx.market.symbols:
            closes = recent_daily_closes(ctx.market, symbol, ctx.bars_per_day, self.lookback_days + 1)
            value = total_return(closes, self.lookback_days)
            if value is None:
                continue  # not enough history yet (e.g. listed recently): skip it
            returns[symbol] = value
        if not returns:
            return None
        ranked = sorted(returns, key=returns.__getitem__, reverse=True)
        winners = {s for s in ranked[:self.top_k] if returns[s] > 0}
        board = ", ".join(f"{name(s)} {returns[s]:+.1%}" for s in ranked[:6])
        self.why = (f"{self.lookback_days}-day returns: {board}. Holding the top {self.top_k} that rose"
                    + ("" if winners else ": none rose, so cash") + ".")
        return {s: 1.0 / self.top_k if s in winners else 0.0 for s in ctx.market.symbols}
