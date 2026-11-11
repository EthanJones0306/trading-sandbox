"""Z-score mean-reversion baseline."""
from __future__ import annotations

from statistics import fmean, pstdev

from sandbox.agents._sizing import buy_order, cash_per_unheld_symbol, held_quantity, sell_all_order
from sandbox.types import Agent, MarketSnapshot, Order, PortfolioView


class MeanReversion(Agent):
    """Per symbol: z = (latest close - mean) / stdev over the last `window` closes
    (population stdev, the latest close included).

    Buys an equal share of cash (across unheld symbols) when z <= entry_z and the
    symbol is not held; sells everything when held and z >= exit_z. Skips a symbol
    until `window` bars exist, and on any bar where the stdev is 0.
    """

    def __init__(
        self,
        window: int = 20,
        entry_z: float = -2.0,
        exit_z: float = 0.0,
        name: str | None = None,
    ):
        if not isinstance(window, int) or isinstance(window, bool) or window < 2:
            raise ValueError(f"window must be an integer >= 2, got {window!r}")
        if entry_z >= exit_z:
            raise ValueError(f"entry_z must be < exit_z, got entry_z={entry_z}, exit_z={exit_z}")
        super().__init__(name)
        self.window = window
        self.entry_z = entry_z
        self.exit_z = exit_z

    def decide(self, market: MarketSnapshot, portfolio: PortfolioView) -> list[Order]:
        orders: list[Order] = []
        why: list[str] = []
        share = cash_per_unheld_symbol(portfolio, market.symbols)
        for symbol in market.symbols:
            closes = [bar.close for bar in market.history(symbol, lookback=self.window)]
            if len(closes) < self.window:
                continue
            stdev = pstdev(closes)
            if stdev == 0.0:
                continue
            z = (closes[-1] - fmean(closes)) / stdev
            held = held_quantity(portfolio, symbol) > 0.0
            order = None
            if not held and z <= self.entry_z:
                order = buy_order(symbol, share, market.price(symbol))
                why.append(f"{symbol} is {z:.2f} standard deviations from its {self.window}-bar average "
                           f"(buy at {self.entry_z:g}), buying")
            elif held and z >= self.exit_z:
                order = sell_all_order(portfolio, symbol)
                why.append(f"{symbol} is back to {z:.2f} standard deviations (sell at {self.exit_z:g}), selling")
            if order is not None:
                orders.append(order)
        self.reason = "; ".join(why) + "." if why else ""
        return orders
