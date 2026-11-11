"""Long/cash trend filter: MACD line vs signal line of daily closes."""
from __future__ import annotations

from sandbox.agents.indicators import check_window, macd, recent_daily_closes
from sandbox.portfolio.base import Context, WeightStrategy, name


class MACDTrend(WeightStrategy):
    """Hold each symbol at 1/N while its MACD line is above the signal line, on daily
    closes (EMAs seeded at the oldest of the last slow + signal closes); otherwise 0.
    Keyword arguments go to WeightStrategy.
    """

    def __init__(self, fast_days: int = 12, slow_days: int = 26, signal_days: int = 9, **kwargs):
        check_window(fast_days, label="fast_days")
        check_window(slow_days, label="slow_days")
        check_window(signal_days, label="signal_days")
        if fast_days >= slow_days:
            raise ValueError(f"fast_days must be < slow_days, got fast_days={fast_days}, slow_days={slow_days}")
        super().__init__(**kwargs)
        self.fast_days = fast_days
        self.slow_days = slow_days
        self.signal_days = signal_days

    def target_weights(self, ctx: Context) -> dict[str, float] | None:
        share = 1.0 / len(ctx.market.symbols)
        weights: dict[str, float] = {}
        states: list[str] = []
        for symbol in ctx.market.symbols:
            closes = recent_daily_closes(ctx.market, symbol, ctx.bars_per_day, self.slow_days + self.signal_days)
            lines = macd(closes, self.fast_days, self.slow_days, self.signal_days)
            if lines is None:
                continue  # not enough history yet (e.g. listed recently): skip it
            line, signal = lines
            weights[symbol] = share if line > signal else 0.0
            states.append(f"{name(symbol)} {'rising' if line > signal else 'falling'} (MACD {line:,.4g} vs signal {signal:,.4g})")
        self.why = f"MACD momentum: {'; '.join(states)}." if states else ""
        return weights or None
