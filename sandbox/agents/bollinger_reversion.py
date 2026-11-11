"""Bollinger-band mean reversion with hysteresis on daily closes."""
from __future__ import annotations

import math

from sandbox.agents.indicators import bollinger, check_window, recent_daily_closes
from sandbox.portfolio.base import Context, WeightStrategy, name


class BollingerReversion(WeightStrategy):
    """Per symbol: enter at 1/N when the latest daily close is below the lower band
    (mean - n_std population stdevs of the last `window_days` closes, latest included),
    stay in until it closes above the middle band, then go to 0.

    The in/out state changes only at decision points and is cleared by reset().
    Keyword arguments go to WeightStrategy.
    """

    def __init__(self, window_days: int = 20, n_std: float = 2.0, **kwargs):
        check_window(window_days, minimum=2, label="window_days")
        if not (math.isfinite(n_std) and n_std > 0):
            raise ValueError(f"n_std must be a finite number > 0, got {n_std!r}")
        super().__init__(**kwargs)
        self.window_days = window_days
        self.n_std = n_std
        self.reset()

    def reset(self) -> None:
        self._entered: set[str] = set()

    def target_weights(self, ctx: Context) -> dict[str, float] | None:
        signals: dict[str, tuple[float, float, float]] = {}
        for symbol in ctx.market.symbols:
            closes = recent_daily_closes(ctx.market, symbol, ctx.bars_per_day, self.window_days)
            bands = bollinger(closes, self.window_days, self.n_std)
            if bands is None:
                continue  # not enough history yet (e.g. listed recently): skip it
            signals[symbol] = (closes[-1], bands[0], bands[1])
        if not signals:
            return None
        self._entered &= set(signals)  # forget symbols that left the market
        for symbol, (close, lower, mid) in signals.items():
            if close < lower:
                self._entered.add(symbol)
            elif close > mid:
                self._entered.discard(symbol)
        share = 1.0 / len(ctx.market.symbols)
        self.why = (f"{self.window_days}-day Bollinger bands (buy below the lower band, sell above the middle): "
                    + "; ".join(f"{name(s)} {c:,.6g} vs lower {lo:,.6g} / middle {mid:,.6g}"
                                for s, (c, lo, mid) in signals.items()) + ".")
        return {s: share if s in self._entered else 0.0 for s in ctx.market.symbols}
