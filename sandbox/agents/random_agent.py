"""Seeded random-trading noise baseline: any real strategy should beat it."""
from __future__ import annotations

import random
from typing import Sequence

from sandbox.agents._sizing import buy_order, sell_all_order
from sandbox.types import Agent, MarketSnapshot, Order, PortfolioView

BUY_FRACTION = 0.10  # share of available cash spent on each random buy


class RandomAgent(Agent):
    """Each bar, per symbol, with probability `trade_prob` flips a coin:
    heads buys with ~10% of cash, tails sells the whole holding (if any).

    The random draws never depend on portfolio state, so a given seed always
    produces the same sequence of coin flips.
    """

    def __init__(self, seed: int = 0, trade_prob: float = 0.05, name: str | None = None):
        if not isinstance(seed, int) or isinstance(seed, bool):
            raise ValueError(f"seed must be an integer, got {seed!r}")
        if not 0.0 <= trade_prob <= 1.0:
            raise ValueError(f"trade_prob must be in [0, 1], got {trade_prob}")
        super().__init__(name)
        self.seed = seed
        self.trade_prob = trade_prob
        self._rng = random.Random(seed)

    def on_start(self, symbols: Sequence[str]) -> None:
        self._rng = random.Random(self.seed)

    def decide(self, market: MarketSnapshot, portfolio: PortfolioView) -> list[Order]:
        orders: list[Order] = []
        cash = portfolio.cash  # cash not yet committed by buys earlier in this bar
        for symbol in market.symbols:
            if self._rng.random() >= self.trade_prob:
                continue
            if self._rng.random() < 0.5:
                spend = cash * BUY_FRACTION
                order = buy_order(symbol, spend, market.price(symbol))
                if order is not None:
                    cash -= spend
            else:
                order = sell_all_order(portfolio, symbol)
            if order is not None:
                orders.append(order)
        self.reason = "Coin flips: this is the random baseline, with no reasoning on purpose."
        return orders
