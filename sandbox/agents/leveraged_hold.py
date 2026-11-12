"""Hold the first symbol at a constant leverage (e.g. 2x SPY on margin), rebalanced as it drifts."""
from __future__ import annotations

import math

from sandbox.portfolio.base import Context
from sandbox.portfolio.leverage import LeveragedStrategy


class LeveragedHold(LeveragedStrategy):
    """Holds the first symbol (e.g. SPY) at `leverage` times the portfolio's value, long, always.

    The position is topped up or trimmed back to the target whenever it drifts by more than
    `min_trade` of the portfolio: the do-it-yourself version of a leveraged ETF, which resets
    every day instead. Pair it with the run's --margin-rate to pay for the borrowed money.
    Keyword arguments go to LeveragedStrategy.
    """

    def __init__(self, leverage: float = 2.0, **kwargs):
        if not (math.isfinite(leverage) and 0 < leverage <= 10):
            raise ValueError(f"leverage must be in (0, 10], got {leverage!r}")
        kwargs.setdefault("max_leverage", leverage)
        super().__init__(**kwargs)
        self.leverage = leverage

    def target_exposures(self, ctx: Context) -> dict[str, float]:
        anchor = ctx.market.symbols[0]
        self.why = (f"Holding {anchor.removesuffix('USDT')} at a constant {self.leverage:g}x, rebalanced when it "
                    f"drifts more than {self.min_trade:.0%} of the portfolio.")
        return {anchor: self.leverage}
