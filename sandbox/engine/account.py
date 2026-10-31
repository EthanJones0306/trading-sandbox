"""In-memory paper-trading account: cash, spot holdings, leveraged positions and history."""
from __future__ import annotations

import math
from types import MappingProxyType
from typing import Mapping

from sandbox.types import (
    Direction,
    Fill,
    LeveragedPosition,
    PortfolioView,
    Rejection,
    SpotHolding,
)


def position_pnl(position: LeveragedPosition, price: float) -> float:
    """Unrealized P&L of a leveraged position at `price` (before fees)."""
    if position.direction == Direction.LONG:
        return position.quantity * (price - position.entry_price)
    return position.quantity * (position.entry_price - price)


def _price(prices: Mapping[str, float], symbol: str) -> float:
    try:
        return prices[symbol]
    except KeyError:
        raise KeyError(f"no price for {symbol!r}; needed to value the account") from None


class Account:
    """Mutable ledger state for one agent. Only the Broker should change it."""

    def __init__(self, name: str, starting_cash: float):
        if not (math.isfinite(starting_cash) and starting_cash > 0):
            raise ValueError(f"starting_cash must be a finite number > 0, got {starting_cash!r}")
        self.name = name
        self.starting_cash = starting_cash
        self.cash: float = starting_cash
        self.holdings: dict[str, SpotHolding] = {}
        self.positions: dict[int, LeveragedPosition] = {}
        self.fills: list[Fill] = []
        self.rejections: list[Rejection] = []
        self._last_position_id = 0

    def next_position_id(self) -> int:
        """Return a fresh position id: 1, 2, 3, ... for this account."""
        self._last_position_id += 1
        return self._last_position_id

    def equity(self, prices: Mapping[str, float]) -> float:
        """Cash + spot market value + sum of max(0, margin + unrealized P&L) over positions."""
        spot = sum(h.quantity * _price(prices, h.symbol) for h in self.holdings.values())
        leveraged = sum(
            max(0.0, p.margin + position_pnl(p, _price(prices, p.symbol)))
            for p in self.positions.values()
        )
        return self.cash + spot + leveraged

    def view(self, prices: Mapping[str, float]) -> PortfolioView:
        """Read-only snapshot; mutating it cannot affect the account."""
        return PortfolioView(
            cash=self.cash,
            holdings=MappingProxyType(dict(self.holdings)),
            positions=tuple(self.positions[i] for i in sorted(self.positions)),
            equity=self.equity(prices),
        )
