"""Moving-average crossover trend follower."""
from __future__ import annotations

from statistics import fmean

from sandbox.agents._sizing import buy_order, cash_per_unheld_symbol, held_quantity, sell_all_order
from sandbox.types import Agent, MarketSnapshot, Order, PortfolioView


class SMACrossover(Agent):
    """Per symbol: buy when the fast SMA of closes crosses above the slow SMA,
    sell everything when it crosses back below.

    A cross on bar t means fast <= slow on bar t-1 and fast > slow on bar t
    (mirrored for a downward cross), so `slow + 1` bars are needed before acting.
    Buys get an equal share of cash across the symbols not currently held.
    """

    def __init__(self, fast: int = 20, slow: int = 50, name: str | None = None):
        for label, value in (("fast", fast), ("slow", slow)):
            if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                raise ValueError(f"{label} must be an integer >= 1, got {value!r}")
        if fast >= slow:
            raise ValueError(f"fast must be < slow, got fast={fast}, slow={slow}")
        super().__init__(name)
        self.fast = fast
        self.slow = slow

    def decide(self, market: MarketSnapshot, portfolio: PortfolioView) -> list[Order]:
        orders: list[Order] = []
        why: list[str] = []
        share = cash_per_unheld_symbol(portfolio, market.symbols)
        for symbol in market.symbols:
            closes = [bar.close for bar in market.history(symbol, lookback=self.slow + 1)]
            if len(closes) < self.slow + 1:
                continue
            fast_prev, fast_now = fmean(closes[-self.fast - 1:-1]), fmean(closes[-self.fast:])
            slow_prev, slow_now = fmean(closes[:-1]), fmean(closes[1:])
            held = held_quantity(portfolio, symbol) > 0.0
            order = None
            if not held and fast_prev <= slow_prev and fast_now > slow_now:
                order = buy_order(symbol, share, market.price(symbol))
                why.append(f"{symbol}: the {self.fast}-bar average crossed above the {self.slow}-bar one "
                           f"({fast_now:,.6g} vs {slow_now:,.6g}), buying")
            elif held and fast_prev >= slow_prev and fast_now < slow_now:
                order = sell_all_order(portfolio, symbol)
                why.append(f"{symbol}: the {self.fast}-bar average crossed below the {self.slow}-bar one "
                           f"({fast_now:,.6g} vs {slow_now:,.6g}), selling")
            if order is not None:
                orders.append(order)
        self.reason = "; ".join(why) + "." if why else ""
        return orders
