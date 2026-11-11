"""RSI mean reversion with hysteresis on daily closes."""
from __future__ import annotations

import math

from sandbox.agents.indicators import check_window, recent_daily_closes, rsi
from sandbox.portfolio.base import Context, WeightStrategy, name


class RSIReversion(WeightStrategy):
    """Per symbol: enter at 1/N when the daily RSI(`period_days`) drops below `entry`,
    stay in until it rises above `exit`, then go to 0.

    RSI is computed over the last period_days + 1 daily closes, so with this window Wilder's
    smoothing reduces to plain averages of the gains and losses. The in/out state changes
    only at decision points and is cleared by reset(). Keyword arguments go to WeightStrategy.
    """

    def __init__(self, period_days: int = 14, entry: float = 35.0, exit: float = 60.0, **kwargs):
        check_window(period_days, label="period_days")
        if not (math.isfinite(entry) and math.isfinite(exit) and 0 < entry < exit < 100):
            raise ValueError(f"need 0 < entry < exit < 100, got entry={entry!r}, exit={exit!r}")
        super().__init__(**kwargs)
        self.period_days = period_days
        self.entry = entry
        self.exit = exit
        self.reset()

    def reset(self) -> None:
        self._entered: set[str] = set()

    def target_weights(self, ctx: Context) -> dict[str, float] | None:
        values: dict[str, float] = {}
        for symbol in ctx.market.symbols:
            closes = recent_daily_closes(ctx.market, symbol, ctx.bars_per_day, self.period_days + 1)
            value = rsi(closes, self.period_days)
            if value is None:
                continue  # not enough history yet (e.g. listed recently): skip it
            values[symbol] = value
        if not values:
            return None
        self._entered &= set(values)  # forget symbols that left the market
        for symbol, value in values.items():
            if value < self.entry:
                self._entered.add(symbol)
            elif value > self.exit:
                self._entered.discard(symbol)
        share = 1.0 / len(ctx.market.symbols)
        self.why = (f"{self.period_days}-day RSI (buy below {self.entry:g}, sell above {self.exit:g}): "
                    + ", ".join(f"{name(s)} {v:.0f}" for s, v in values.items()) + ".")
        return {s: share if s in self._entered else 0.0 for s in ctx.market.symbols}
