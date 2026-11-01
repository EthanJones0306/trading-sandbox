"""When a weight-based strategy is allowed to trade."""
from __future__ import annotations

import math
from collections import deque
from typing import TYPE_CHECKING, Mapping, Sequence

from sandbox.types import Order, Side

if TYPE_CHECKING:
    from sandbox.portfolio.base import Context

DAY_MS = 86_400_000
YEAR_MS = 365 * DAY_MS


class RebalancePolicy:
    """Calendar schedule plus an optional yearly turnover budget.

    * `every`: re-evaluate targets every N bars (24 = daily on hourly bars).
    * `max_annual_turnover`: cap on the value BOUGHT over the trailing 365 days, as a
      multiple of portfolio value (1.0 = buying the whole portfolio's value once a year).
      Sells are never blocked, so exits and risk cuts always happen; buys that would
      exceed the cap are skipped.

    Per-asset drift bands live in the order step (WeightStrategy.min_trade).
    """

    def __init__(self, every: int = 24, max_annual_turnover: float | None = None):
        if not (isinstance(every, int) and every >= 1):
            raise ValueError("rebalance every must be an int >= 1")
        if max_annual_turnover is not None and not (
            math.isfinite(max_annual_turnover) and max_annual_turnover > 0
        ):
            raise ValueError("max_annual_turnover must be a finite number > 0")
        self.every = every
        self.max_annual_turnover = max_annual_turnover
        self.reset()

    def reset(self) -> None:
        self._trades: deque[tuple[int, float]] = deque()  # (time, turnover)
        self.skipped = 0
        self.rebalances = 0

    def due(self, ctx: "Context") -> bool:
        return ctx.bar_index % self.every == 0

    def approve(self, orders: Sequence[Order], prices: Mapping[str, float], ctx: "Context") -> list[Order]:
        """The orders allowed to go ahead, recording them against the budget.

        The budget limits buying only: sells (which cut risk) always go ahead and are not
        charged. If this rebalance's buys don't fit in what's left of the budget, the buys
        are dropped and only the sells go ahead.
        """
        orders = list(orders)
        bought = self._bought(orders, prices, ctx)
        self._expire(ctx)
        if self.max_annual_turnover is not None and bought > 0 and self.used() + bought > self.max_annual_turnover:
            self.skipped += 1
            orders, bought = [o for o in orders if o.side != Side.BUY], 0.0
        if orders:
            self._trades.append((ctx.market.time, bought))
            self.rebalances += 1
        return orders

    def record(self, orders: Sequence[Order], prices: Mapping[str, float], ctx: "Context") -> None:
        """Count trades that must happen regardless of the budget (e.g. a drawdown breaker)."""
        if orders:
            self._expire(ctx)
            self._trades.append((ctx.market.time, self._bought(orders, prices, ctx)))

    def _bought(self, orders: Sequence[Order], prices: Mapping[str, float], ctx: "Context") -> float:
        equity = ctx.portfolio.equity
        value = sum(o.quantity * prices[o.symbol] for o in orders if o.side == Side.BUY)
        return value / equity if equity > 0 else 0.0

    def _expire(self, ctx: "Context") -> None:
        while self._trades and self._trades[0][0] <= ctx.market.time - YEAR_MS:
            self._trades.popleft()

    def used(self) -> float:
        """Value bought in the trailing year, as a multiple of portfolio value."""
        return sum(t for _, t in self._trades)

    def summary(self) -> dict:
        return {
            "every": self.every,
            "max_annual_turnover": self.max_annual_turnover,
            "rebalances": self.rebalances,
            "skipped_for_turnover": self.skipped,
        }
