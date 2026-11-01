"""Shadow track records: what each specialist would have earned, without placing orders."""
from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import asdict, dataclass
from statistics import fmean, stdev
from typing import Mapping

from sandbox.portfolio.policy import DAY_MS, YEAR_MS


@dataclass(frozen=True)
class SpecialistReport:
    """A specialist's current wish and its shadow record, as of one time.

    Returns, volatility and drawdowns are fractions (0.1 = 10%); None means not enough history.
    `turnover_30d` is the value traded (buys plus sells) over the last 30 days as a multiple of
    equity: going from cash to fully invested is 1.0, switching fully from one asset to another 2.0.
    """
    name: str
    description: str
    weights: Mapping[str, float]  # what it wants now, per symbol
    days_live: float  # days of shadow history
    return_7d: float | None
    return_30d: float | None
    return_90d: float | None
    volatility_30d: float | None  # annualized, 365-day year
    sharpe_30d: float | None  # annualized mean / stdev of per-update returns, risk-free rate 0
    drawdown: float  # current fall from the peak
    max_drawdown: float
    turnover_30d: float

    def to_dict(self) -> dict:
        out = asdict(self)
        out["weights"] = dict(self.weights)
        return out


class ShadowBook:
    """A specialist's simulated equity curve, starting at 1.0 in cash.

    Each `update` first applies the price moves since the previous update to the previous
    weights, then switches to the new weights, paying `cost_rate` on the value traded.
    The book is assumed to be rebalanced back to its weights at every update (no drift
    between updates). Statistics use the post-cost equity recorded at each update.
    """

    def __init__(self, name: str, description: str, cost_rate: float):
        # Below 0.5 the cost of a full switch (2x equity traded) stays under the equity.
        if not (math.isfinite(cost_rate) and 0 <= cost_rate < 0.5):
            raise ValueError(f"cost_rate must be in [0, 0.5), got {cost_rate!r}")
        self.name = name
        self.description = description
        self.cost_rate = cost_rate
        self.weights: dict[str, float] = {}
        self.equity = 1.0
        self._prices: dict[str, float] = {}
        self._times: list[int] = []
        self._equities: list[float] = []
        self._turnovers: list[float] = []
        self._peak = 1.0
        self._max_drawdown = 0.0

    def update(self, time_ms: int, prices: Mapping[str, float], weights: Mapping[str, float] | None) -> None:
        """Record one step at `time_ms` (strictly after the last). `weights` None keeps the current ones."""
        if self._times and time_ms <= self._times[-1]:
            raise ValueError(f"update times must increase; got {time_ms} after {self._times[-1]}")
        if self._prices:
            self.equity *= 1 + sum(w * (prices[s] / self._prices[s] - 1) for s, w in self.weights.items() if w)
        turnover = 0.0
        if weights is not None:
            symbols = set(weights) | set(self.weights)
            turnover = sum(abs(weights.get(s, 0.0) - self.weights.get(s, 0.0)) for s in symbols)
            self.equity *= 1 - self.cost_rate * turnover
            self.weights = dict(weights)
        self._prices = dict(prices)
        self._times.append(time_ms)
        self._equities.append(self.equity)
        self._turnovers.append(turnover)
        self._peak = max(self._peak, self.equity)
        self._max_drawdown = max(self._max_drawdown, self._drawdown())

    def report(self, time_ms: int) -> SpecialistReport:
        """The record as of `time_ms`, which must not be before the last update."""
        times, equities = self._times, self._equities
        if times and time_ms < times[-1]:
            raise ValueError(f"report time {time_ms} is before the last update at {times[-1]}")
        window_start = bisect_right(times, time_ms - 30 * DAY_MS)  # first update inside the 30 days
        first = max(window_start, 1)  # each return needs the update before it
        returns = [equities[i] / equities[i - 1] - 1 for i in range(first, len(times))]
        volatility = sharpe = None
        if len(returns) >= 2:
            periods_per_year = YEAR_MS * len(returns) / (times[-1] - times[first - 1])
            sd = stdev(returns)
            volatility = sd * math.sqrt(periods_per_year)
            if sd > 0:
                sharpe = fmean(returns) / sd * math.sqrt(periods_per_year)
        return SpecialistReport(
            name=self.name,
            description=self.description,
            weights=dict(self.weights),
            days_live=(time_ms - times[0]) / DAY_MS if times else 0.0,
            return_7d=self._return_since(time_ms - 7 * DAY_MS),
            return_30d=self._return_since(time_ms - 30 * DAY_MS),
            return_90d=self._return_since(time_ms - 90 * DAY_MS),
            volatility_30d=volatility,
            sharpe_30d=sharpe,
            drawdown=self._drawdown(),
            max_drawdown=self._max_drawdown,
            turnover_30d=sum(self._turnovers[window_start:]),
        )

    def _return_since(self, cutoff_ms: float) -> float | None:
        """Return from the latest update at or before `cutoff_ms` to now; None if history is shorter."""
        index = bisect_right(self._times, cutoff_ms) - 1
        return self.equity / self._equities[index] - 1 if index >= 0 else None

    def _drawdown(self) -> float:
        return 1 - self.equity / self._peak
