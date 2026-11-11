"""Inverse-volatility weighting on daily closes."""
from __future__ import annotations

from sandbox.agents.indicators import check_window, daily_volatility, recent_daily_closes
from sandbox.portfolio.base import Context, WeightStrategy, name


class InverseVol(WeightStrategy):
    """Fully invested, each symbol weighted by 1 / its daily volatility over `lookback_days`.

    A symbol with zero volatility gets weight 0 (all cash if every symbol is flat).
    Keyword arguments go to WeightStrategy.
    """

    def __init__(self, lookback_days: int = 30, **kwargs):
        check_window(lookback_days, minimum=2, label="lookback_days")
        super().__init__(**kwargs)
        self.lookback_days = lookback_days

    def target_weights(self, ctx: Context) -> dict[str, float] | None:
        vols: dict[str, float] = {}
        for symbol in ctx.market.symbols:
            closes = recent_daily_closes(ctx.market, symbol, ctx.bars_per_day, self.lookback_days + 1)
            vol = daily_volatility(closes, self.lookback_days)
            if vol is not None:
                vols[symbol] = vol
        if not vols:
            return None
        inverse = {s: 1.0 / vol for s, vol in vols.items() if vol > 0}
        total = sum(inverse.values())
        self.why = (f"Daily volatility over {self.lookback_days} days: "
                    + ", ".join(f"{name(s)} {v:.2%}" for s, v in vols.items()) + "; calmer assets get more.")
        return {s: inverse[s] / total if s in inverse else 0.0 for s in ctx.market.symbols}
