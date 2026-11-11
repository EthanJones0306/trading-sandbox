"""Equal-weight buy-and-hold baseline."""
from __future__ import annotations

from typing import Sequence

from sandbox.agents._sizing import buy_order
from sandbox.types import Agent, MarketSnapshot, Order, PortfolioView


class BuyAndHold(Agent):
    """On the first decision, splits cash equally across all symbols and buys; then holds forever."""

    def __init__(self, name: str | None = None):
        super().__init__(name)
        self._invested = False

    def on_start(self, symbols: Sequence[str]) -> None:
        self._invested = False

    def decide(self, market: MarketSnapshot, portfolio: PortfolioView) -> list[Order]:
        if self._invested or not market.symbols:
            return []
        self._invested = True
        self.reason = (f"First decision: splitting the cash equally across {len(market.symbols)} assets "
                       "and holding them from now on.")
        share = portfolio.cash / len(market.symbols)
        orders = (buy_order(symbol, share, market.price(symbol)) for symbol in market.symbols)
        return [order for order in orders if order is not None]
