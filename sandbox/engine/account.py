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


# Share of spot holdings' value that counts as collateral for new positions under cross margin
# (exchanges apply a haircut of about 5-10% for majors like BTC and ETH).
SPOT_COLLATERAL = 0.9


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
    """Mutable ledger state for one agent. Only the Broker should change it.

    `cross_margin`: leveraged positions share the whole account as margin (like an exchange's
    cross-margin mode, which hedged books use): a losing position reduces equity below its own
    margin instead of being cut off at zero, and only the account as a whole is liquidated (see
    Broker.check_liquidations). Otherwise each position is isolated: it can lose at most its margin.
    """

    def __init__(self, name: str, starting_cash: float, cross_margin: bool = False):
        if not (math.isfinite(starting_cash) and starting_cash > 0):
            raise ValueError(f"starting_cash must be a finite number > 0, got {starting_cash!r}")
        self.name = name
        self.cross_margin = cross_margin
        self.marks: dict[str, float] = {}  # latest closes (set by the runner), to value open positions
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
        """Cash + spot market value + positions' margin + unrealized P&L.

        Isolated positions count at least 0 each (they can lose at most their margin); with
        cross margin they add up as they are, and the total is floored at 0.
        """
        spot = sum(h.quantity * _price(prices, h.symbol) for h in self.holdings.values())
        values = [p.margin + position_pnl(p, _price(prices, p.symbol)) for p in self.positions.values()]
        if self.cross_margin:
            return max(0.0, self.cash + spot + sum(values))
        return self.cash + spot + sum(max(0.0, v) for v in values)

    def free_margin(self) -> float:
        """What new positions can be opened against: cash, plus (with cross margin) the open
        positions' unrealized P&L at the latest marks, which an exchange counts as balance, and
        spot holdings as collateral at SPOT_COLLATERAL of their value (portfolio margin). Without
        marks yet, holdings count at their cost."""
        if not self.cross_margin:
            return self.cash
        pnl = sum(position_pnl(p, self.marks.get(p.symbol, p.entry_price)) for p in self.positions.values())
        spot = sum(h.quantity * self.marks.get(h.symbol, h.avg_price) for h in self.holdings.values())
        return self.cash + pnl + SPOT_COLLATERAL * spot

    def view(self, prices: Mapping[str, float]) -> PortfolioView:
        """Read-only snapshot; mutating it cannot affect the account."""
        return PortfolioView(
            cash=self.cash,
            holdings=MappingProxyType(dict(self.holdings)),
            positions=tuple(self.positions[i] for i in sorted(self.positions)),
            equity=self.equity(prices),
        )
