"""When a weight-based strategy is allowed to trade."""
from __future__ import annotations

import math
from collections import deque
from typing import TYPE_CHECKING, Mapping, Sequence

from sandbox.types import Order

if TYPE_CHECKING:
    from sandbox.portfolio.base import Context

DAY_MS = 86_400_000
YEAR_MS = 365 * DAY_MS


class RebalancePolicy:
    """Calendar schedule plus an optional yearly turnover budget.

    * `every`: re-evaluate targets every N bars (24 = daily on hourly bars).
    * `max_annual_turnover`: cap on traded value over the trailing 365 days, as a
      multiple of portfolio value, counting buys and sells (1.0 = trading the whole
      portfolio's value once a year). A rebalance that would exceed it is skipped.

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

    def allow(self, orders: Sequence[Order], prices: Mapping[str, float], ctx: "Context") -> bool:
        """Record and allow these orders, or refuse them if they'd break the turnover budget."""
        turnover = self._turnover(orders, prices, ctx)
        self._expire(ctx)
        if self.max_annual_turnover is not None and self.used() + turnover > self.max_annual_turnover:
            self.skipped += 1
            return False
        self._trades.append((ctx.market.time, turnover))
        self.rebalances += 1
        return True

    def record(self, orders: Sequence[Order], prices: Mapping[str, float], ctx: "Context") -> None:
        """Count trades that must happen regardless of the budget (e.g. a drawdown breaker)."""
        if orders:
            self._expire(ctx)
            self._trades.append((ctx.market.time, self._turnover(orders, prices, ctx)))

    def _turnover(self, orders: Sequence[Order], prices: Mapping[str, float], ctx: "Context") -> float:
        equity = ctx.portfolio.equity
        return sum(o.quantity * prices[o.symbol] for o in orders) / equity if equity > 0 else 0.0

    def _expire(self, ctx: "Context") -> None:
        while self._trades and self._trades[0][0] <= ctx.market.time - YEAR_MS:
            self._trades.popleft()

    def used(self) -> float:
        """Turnover recorded in the trailing year (as of the last call to allow)."""
        return sum(t for _, t in self._trades)

    def summary(self) -> dict:
        return {
            "every": self.every,
            "max_annual_turnover": self.max_annual_turnover,
            "rebalances": self.rebalances,
            "skipped_for_turnover": self.skipped,
        }
