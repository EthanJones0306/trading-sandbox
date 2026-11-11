"""Leveraged long/short trend on the anchor (Bitcoin), sized to a volatility target."""
from __future__ import annotations

import math

from sandbox.agents.indicators import check_window, daily_volatility, recent_daily_closes, sma
from sandbox.portfolio.base import Context
from sandbox.portfolio.leverage import LeveragedStrategy


class LeveredTrend(LeveragedStrategy):
    """Long the anchor (first symbol, e.g. BTCUSDT) while it closes above its `trend_days` daily
    average, and short it (`allow_short` = 1) or flat while below.

    Size = `target_vol` / the anchor's `vol_days` yearly volatility, capped at `max_leverage`:
    calm uptrends get leverage, wild markets get less than 1x. This is volatility-scaled
    time-series momentum. Keyword arguments go to LeveragedStrategy.
    """

    def __init__(self, trend_days: int = 200, target_vol: float = 0.5, vol_days: int = 30,
                 allow_short: int = 1, **kwargs):
        check_window(trend_days, minimum=2, label="trend_days")
        check_window(vol_days, minimum=2, label="vol_days")
        if not (math.isfinite(target_vol) and target_vol > 0):
            raise ValueError(f"target_vol must be > 0, got {target_vol!r}")
        if allow_short not in (0, 1):
            raise ValueError(f"allow_short must be 0 or 1, got {allow_short!r}")
        super().__init__(**kwargs)
        self.trend_days = trend_days
        self.target_vol = target_vol
        self.vol_days = vol_days
        self.allow_short = allow_short

    def target_exposures(self, ctx: Context) -> dict[str, float] | None:
        market, per_day = ctx.market, ctx.bars_per_day
        anchor = market.symbols[0]
        if anchor not in self.tradable(market):
            return {}  # no perpetual market yet: stay flat
        closes = recent_daily_closes(market, anchor, per_day, max(self.trend_days, self.vol_days + 1))
        average, vol = sma(closes, self.trend_days), daily_volatility(closes, self.vol_days)
        if average is None or not vol:
            return None
        days_per_year = ctx.annualization / per_day
        yearly = vol * math.sqrt(days_per_year)
        size = min(self.max_leverage, self.target_vol / yearly)
        up = closes[-1] >= average
        self.why = (f"{anchor.removesuffix('USDT')} closed at {closes[-1]:,.6g} vs its {self.trend_days}-day average "
                    f"of {average:,.6g}: {'uptrend, long' if up else 'downtrend, ' + ('short' if self.allow_short else 'flat')}. "
                    f"Its {self.vol_days}-day volatility is {yearly:.0%} a year, so size = {self.target_vol:.0%} target / "
                    f"{yearly:.0%} = {self.target_vol / yearly:.2f}x" + (f", capped at {self.max_leverage:g}x" if
                                                                          size < self.target_vol / yearly else "") + ".")
        if up:
            return {anchor: size}
        return {anchor: -size} if self.allow_short else {}
