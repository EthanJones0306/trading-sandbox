"""Hand-built MarketSnapshot / PortfolioView fakes for agent tests."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Sequence

from sandbox.types import Agent, Candle, MarketOrder, Order, PortfolioView, Side, SpotHolding

BAR_MS = 60_000


@dataclass
class FakeMarket:
    """Snapshot after bar `index` has closed; candles are flat bars at each close."""

    closes: Mapping[str, Sequence[float]]
    index: int
    lookbacks: list[int | None] = field(default_factory=list)  # every lookback requested

    @property
    def symbols(self) -> tuple[str, ...]:
        return tuple(self.closes)

    @property
    def time(self) -> int:
        return self.index * BAR_MS

    def price(self, symbol: str) -> float:
        return self.closes[symbol][self.index]

    def history(self, symbol: str, lookback: int | None = None) -> list[Candle]:
        self.lookbacks.append(lookback)
        start = 0 if lookback is None else max(0, self.index + 1 - lookback)
        return [
            Candle(symbol, i * BAR_MS, c, c, c, c, 1.0)
            for i, c in enumerate(self.closes[symbol][start:self.index + 1], start)
        ]


def portfolio(cash: float, holdings: Mapping[str, float] | None = None) -> PortfolioView:
    """A spot-only portfolio; holdings map symbol -> quantity (avg_price is irrelevant here)."""
    spot = {s: SpotHolding(s, q, 1.0) for s, q in (holdings or {}).items()}
    return PortfolioView(cash=cash, holdings=spot, positions=(), equity=cash)


def replay(
    agent: Agent, closes: Mapping[str, Sequence[float]], cash: float
) -> list[list[Order]]:
    """Run `agent` over every bar, returning the orders from each decide call.

    Orders fill cost-free at the close the agent just saw (good enough for signal
    tests); buying with more cash than is available, or selling more than is held,
    fails the test.
    """
    holdings: dict[str, float] = {}
    n_bars = len(next(iter(closes.values())))
    agent.on_start(tuple(closes))
    decisions: list[list[Order]] = []
    for index in range(n_bars):
        orders = agent.decide(FakeMarket(closes, index), portfolio(cash, holdings))
        decisions.append(orders)
        for order in orders:
            assert isinstance(order, MarketOrder)
            price = closes[order.symbol][index]
            if order.side is Side.BUY:
                cash -= order.quantity * price
                assert cash >= 0.0, "agent overspent its cash"
                holdings[order.symbol] = holdings.get(order.symbol, 0.0) + order.quantity
            else:
                assert order.quantity <= holdings.get(order.symbol, 0.0), "agent oversold"
                cash += order.quantity * price
                holdings[order.symbol] -= order.quantity
        holdings = {s: q for s, q in holdings.items() if q > 0}
    return decisions
