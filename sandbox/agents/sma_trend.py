"""Long/cash trend filter: fast vs slow SMA of daily closes."""
from __future__ import annotations

from sandbox.agents.indicators import check_window, recent_daily_closes, sma
from sandbox.portfolio.base import Context, WeightStrategy, name


class SMATrend(WeightStrategy):
    """Hold each symbol at 1/N while its `fast_days` SMA of daily closes is above its
    `slow_days` SMA; otherwise 0. Keyword arguments go to WeightStrategy.
    """

    def __init__(self, fast_days: int = 20, slow_days: int = 50, **kwargs):
        check_window(fast_days, label="fast_days")
        check_window(slow_days, label="slow_days")
        if fast_days >= slow_days:
            raise ValueError(f"fast_days must be < slow_days, got fast_days={fast_days}, slow_days={slow_days}")
        super().__init__(**kwargs)
        self.fast_days = fast_days
        self.slow_days = slow_days

    def target_weights(self, ctx: Context) -> dict[str, float] | None:
        share = 1.0 / len(ctx.market.symbols)
        weights: dict[str, float] = {}
        states: list[str] = []
        for symbol in ctx.market.symbols:
            closes = recent_daily_closes(ctx.market, symbol, ctx.bars_per_day, self.slow_days)
            fast, slow = sma(closes, self.fast_days), sma(closes, self.slow_days)
            if slow is None:
                continue  # not enough history yet (e.g. listed recently): skip it
            weights[symbol] = share if fast > slow else 0.0
            states.append(f"{name(symbol)} {'up' if fast > slow else 'down'} ({fast:,.6g} vs {slow:,.6g})")
        self.why = f"{self.fast_days}-day vs {self.slow_days}-day average: {'; '.join(states)}." if states else ""
        return weights or None
