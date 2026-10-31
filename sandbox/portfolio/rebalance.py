"""Turn target weights into spot orders. Shared by every weight-based agent."""
from __future__ import annotations

from typing import Mapping

from sandbox.types import MarketOrder, Order, PortfolioView, Side

CASH_RESERVE = 0.01  # keep 1% of portfolio value in cash for costs and price gaps


def rebalance_orders(
    portfolio: PortfolioView,
    prices: Mapping[str, float],
    targets: Mapping[str, float],
    *,
    threshold: float = 0.02,
    cost_rate: float = 0.0015,
    reserve: float = CASH_RESERVE,
) -> list[Order]:
    """Spot orders that move the portfolio toward target weights. Sells come first.

    Trades smaller than `threshold` of portfolio value are skipped, except selling out
    of an asset whose target is 0. At least `reserve` of portfolio value stays in cash:
    targets totalling more than 1 - reserve are scaled down to that total (lower totals
    are used as given, so a 48% target means 48%). Buys are also scaled down to fit the
    cash available after sells, net of costs, keeping `reserve` of headroom for the next
    open being higher.
    """
    equity = portfolio.equity
    if equity <= 0:
        return []
    total = sum(targets.values())
    investable = equity * min(1.0, (1 - reserve) / total) if total > 0 else equity
    sells: list[Order] = []
    wanted: list[tuple[str, float]] = []
    freed = 0.0
    for symbol, weight in targets.items():
        price = prices[symbol]
        held = portfolio.holdings.get(symbol)
        quantity = held.quantity if held else 0.0
        current = quantity * price
        diff = weight * investable - current
        if weight <= 0 and quantity > 0:
            sells.append(MarketOrder(symbol, Side.SELL, quantity))
            freed += current
        elif abs(diff) < threshold * equity:
            continue
        elif diff < 0:
            sell_qty = min(quantity, -diff / price)
            sells.append(MarketOrder(symbol, Side.SELL, sell_qty))
            freed += sell_qty * price
        else:
            wanted.append((symbol, diff))

    budget = max(0.0, (portfolio.cash + freed * (1 - cost_rate)) * (1 - reserve))
    need = sum(amount for _, amount in wanted)
    scale = min(1.0, budget / need) if need > 0 else 0.0
    buys: list[Order] = []
    for symbol, amount in wanted:
        quantity = amount * scale / (prices[symbol] * (1 + cost_rate))
        if quantity * prices[symbol] > 1e-6:
            buys.append(MarketOrder(symbol, Side.BUY, quantity))
    return sells + buys
