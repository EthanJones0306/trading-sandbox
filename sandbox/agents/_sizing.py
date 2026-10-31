"""Order-sizing helpers shared by the baseline agents (spot, long-only)."""
from __future__ import annotations

from typing import Sequence

from sandbox.types import MarketOrder, PortfolioView, Side

DEFAULT_BUFFER = 0.01  # keep 1% of the spend back to cover fees and slippage
MIN_NOTIONAL = 1e-6  # spends below this (after the buffer) are not worth an order


def buy_quantity(cash_to_spend: float, price: float, buffer: float = DEFAULT_BUFFER) -> float:
    """Units to buy with `cash_to_spend`, holding back `buffer` of it for costs.

    Returns 0.0 when the price is not positive or the amount is too small to trade.
    """
    if not 0.0 <= buffer < 1.0:
        raise ValueError(f"buffer must be in [0, 1), got {buffer}")
    spend = cash_to_spend * (1.0 - buffer)
    if price <= 0.0 or spend < MIN_NOTIONAL:
        return 0.0
    return spend / price


def held_quantity(portfolio: PortfolioView, symbol: str) -> float:
    """Spot units of `symbol` held (0.0 if none)."""
    holding = portfolio.holdings.get(symbol)
    return holding.quantity if holding is not None else 0.0


def cash_per_unheld_symbol(portfolio: PortfolioView, symbols: Sequence[str]) -> float:
    """Cash divided equally among the symbols not currently held (0.0 if all are held)."""
    unheld = sum(1 for symbol in symbols if held_quantity(portfolio, symbol) <= 0.0)
    return portfolio.cash / unheld if unheld else 0.0


def buy_order(symbol: str, cash_to_spend: float, price: float) -> MarketOrder | None:
    """A market buy sized by `buy_quantity`, or None if there is nothing to buy."""
    quantity = buy_quantity(cash_to_spend, price)
    return MarketOrder(symbol, Side.BUY, quantity) if quantity > 0.0 else None


def sell_all_order(portfolio: PortfolioView, symbol: str) -> MarketOrder | None:
    """A market sell of the entire holding of `symbol`, or None if nothing is held."""
    quantity = held_quantity(portfolio, symbol)
    return MarketOrder(symbol, Side.SELL, quantity) if quantity > 0.0 else None
