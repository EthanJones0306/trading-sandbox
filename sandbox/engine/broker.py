"""Paper broker: fills orders at a bar's open with slippage and fees, and liquidates positions."""
from __future__ import annotations

import math
from dataclasses import replace
from typing import Mapping

from sandbox.engine.account import Account, position_pnl
from sandbox.types import (
    Candle,
    ClosePosition,
    CostModel,
    Direction,
    Fill,
    FillKind,
    LeveragedPosition,
    MarketOrder,
    OpenPosition,
    Order,
    Rejection,
    Side,
    SpotHolding,
)

# Relative tolerance for selling a whole holding despite floating-point noise.
SELL_ALL_TOLERANCE = 1e-9
# A market buy that costs a little more than the cash (the open gapped up from the close the
# order was sized at) is filled for what the cash covers, if that is at least this share of it.
# Anything shorter is rejected, so an order sized far beyond the cash is still reported.
MIN_FILL_SHARE = 0.9


def liquidation_price(
    direction: Direction, entry: float, leverage: float, maintenance_rate: float
) -> float:
    """Isolated-margin liquidation price: long E*(1+m-1/lev), short E*(1-m+1/lev)."""
    if direction == Direction.LONG:
        return entry * (1 + maintenance_rate - 1 / leverage)
    return entry * (1 - maintenance_rate + 1 / leverage)


def _is_positive(x: float) -> bool:
    return math.isfinite(x) and x > 0


def _coerce(enum, value):
    """Accept an enum member or its value in any case ("BUY", "long"); None if invalid."""
    try:
        return enum(value.lower() if isinstance(value, str) else value)
    except ValueError:
        return None


class Broker:
    """Executes orders against an Account. Deterministic: no clock, no randomness."""

    def __init__(self, cost: CostModel = CostModel()):
        self.cost = cost

    # --- public API ---------------------------------------------------------

    def execute(self, account: Account, order: Order, bar: Candle, time: int) -> Fill | Rejection:
        """Fill `order` at `bar.open`, record the result on the account and return it.

        Bad orders become a Rejection. Raises TypeError for a non-order and ValueError
        when `bar` is for a different symbol than the order.
        """
        if isinstance(order, MarketOrder):
            self._check_symbol(order.symbol, bar)
            side = _coerce(Side, order.side)
            if side is None:
                result = Rejection(time, order, f"side must be 'buy' or 'sell', got {order.side!r}")
            elif side == Side.BUY:
                result = self._buy(account, replace(order, side=side), bar, time)
            else:
                result = self._sell(account, replace(order, side=side), bar, time)
        elif isinstance(order, OpenPosition):
            self._check_symbol(order.symbol, bar)
            direction = _coerce(Direction, order.direction)
            if direction is None:
                result = Rejection(
                    time, order, f"direction must be 'long' or 'short', got {order.direction!r}"
                )
            else:
                result = self._open(account, replace(order, direction=direction), bar, time)
        elif isinstance(order, ClosePosition):
            result = self._close(account, order, bar, time)
        else:
            raise TypeError(f"not an order: {order!r}")

        if isinstance(result, Fill):
            account.fills.append(result)
        else:
            account.rejections.append(result)
        return result

    def check_liquidations(
        self, account: Account, bars: Mapping[str, Candle], time: int
    ) -> list[Fill]:
        """Liquidate every open position (in id order) whose bar's low/high touched its
        liquidation price. Records the fills on the account and returns them.

        With cross margin, the account is liquidated as a whole instead: when its equity, with
        each symbol at the worst price of its bar for the account's net exposure to it (low if
        net long, high if net short), no longer covers the maintenance margin of all positions,
        every position is closed and the account's cash is lost, as on an exchange. Spot
        holdings count toward that equity and are kept.
        """
        if account.cross_margin:
            return self._check_cross(account, bars, time)
        fills = []
        for position_id in sorted(account.positions):
            position = account.positions[position_id]
            bar = bars.get(position.symbol)
            if bar is None:
                continue
            if position.direction == Direction.LONG:
                hit = bar.low <= position.liquidation_price
            else:
                hit = bar.high >= position.liquidation_price
            if hit:
                fills.append(self._liquidate(account, position, time))
        account.fills.extend(fills)
        return fills

    def _check_cross(self, account: Account, bars: Mapping[str, Candle], time: int) -> list[Fill]:
        if not account.positions:
            return []
        # Each symbol at the extreme of its bar that hurts the account's NET exposure to it
        # (spot + longs - shorts): the low if net long, the high if net short. A hedge (spot long
        # with a perpetual short) is valued at one price, not at two contradictory extremes.
        net: dict[str, float] = {}
        for h in account.holdings.values():
            net[h.symbol] = net.get(h.symbol, 0.0) + h.quantity
        for p in account.positions.values():
            net[p.symbol] = net.get(p.symbol, 0.0) + (p.quantity if p.direction == Direction.LONG else -p.quantity)
        if any(symbol not in bars for symbol in net):
            return []
        worst_price = {s: bars[s].low if x >= 0 else bars[s].high for s, x in net.items()}
        worst, maintenance = account.cash, 0.0
        for h in account.holdings.values():
            worst += h.quantity * worst_price[h.symbol]
        for p in account.positions.values():
            price = worst_price[p.symbol]
            worst += p.margin + position_pnl(p, price)
            maintenance += self.cost.maintenance_rate * p.quantity * price
        if worst > maintenance:
            return []
        fills = []
        for position_id in sorted(account.positions):
            p = account.positions.pop(position_id)
            price = worst_price[p.symbol]
            fills.append(Fill(time, FillKind.LIQUIDATION, p.symbol, p.quantity, price, 0.0,
                              realized_pnl=position_pnl(p, price), position_id=p.id))
        account.cash = 0.0
        account.fills.extend(fills)
        return fills

    # --- order handlers -----------------------------------------------------

    def _buy(self, account: Account, order: MarketOrder, bar: Candle, time: int) -> Fill | Rejection:
        qty = order.quantity
        if not _is_positive(qty):
            return Rejection(time, order, f"quantity must be a finite number > 0, got {qty!r}")
        price = self._price_paying(bar.open)
        notional = qty * price
        fee = self._fee(notional)
        if account.cash < notional + fee:
            affordable = account.cash / (price * (1 + self.cost.fee_bps / 10_000))
            if affordable < qty * MIN_FILL_SHARE:
                return Rejection(
                    time, order,
                    f"insufficient cash: need {notional + fee:.8g} (incl. fee {fee:.8g}), "
                    f"have {account.cash:.8g}",
                )
            qty = affordable * (1 - 1e-12)  # a hair under, so rounding never overdraws
            notional = qty * price
            fee = self._fee(notional)
        account.cash -= notional + fee
        held = account.holdings.get(order.symbol)
        if held is None:
            account.holdings[order.symbol] = SpotHolding(order.symbol, qty, price)
        else:
            total = held.quantity + qty
            avg = (held.quantity * held.avg_price + notional) / total
            account.holdings[order.symbol] = SpotHolding(order.symbol, total, avg)
        return Fill(time, FillKind.SPOT_BUY, order.symbol, qty, price, fee)

    def _sell(self, account: Account, order: MarketOrder, bar: Candle, time: int) -> Fill | Rejection:
        qty = order.quantity
        if not _is_positive(qty):
            return Rejection(time, order, f"quantity must be a finite number > 0, got {qty!r}")
        held = account.holdings.get(order.symbol)
        if held is None:
            return Rejection(time, order, f"no {order.symbol} holding to sell")
        sells_all = abs(qty - held.quantity) <= held.quantity * SELL_ALL_TOLERANCE
        if sells_all:
            qty = held.quantity
        elif qty > held.quantity:
            return Rejection(
                time, order, f"cannot sell {qty:.8g} {order.symbol}: only {held.quantity:.8g} held"
            )
        price = self._price_receiving(bar.open)
        notional = qty * price
        fee = self._fee(notional)
        account.cash += notional - fee
        if sells_all:
            del account.holdings[order.symbol]
        else:
            account.holdings[order.symbol] = SpotHolding(
                order.symbol, held.quantity - qty, held.avg_price
            )
        pnl = qty * (price - held.avg_price)
        return Fill(time, FillKind.SPOT_SELL, order.symbol, qty, price, fee, realized_pnl=pnl)

    def _open(self, account: Account, order: OpenPosition, bar: Candle, time: int) -> Fill | Rejection:
        margin, leverage = order.margin, order.leverage
        if not _is_positive(margin):
            return Rejection(time, order, f"margin must be a finite number > 0, got {margin!r}")
        if not (math.isfinite(leverage) and leverage >= 1):
            return Rejection(time, order, f"leverage must be a finite number >= 1, got {leverage!r}")
        long = order.direction == Direction.LONG
        price = self._price_paying(bar.open) if long else self._price_receiving(bar.open)
        if order.quantity is not None:
            if not _is_positive(order.quantity):
                return Rejection(time, order, f"quantity must be a finite number > 0, got {order.quantity!r}")
            margin = order.quantity * price / leverage
        liq = liquidation_price(order.direction, price, leverage, self.cost.maintenance_rate)
        if (liq >= bar.open) if long else (liq <= bar.open):
            return Rejection(
                time, order,
                f"leverage {leverage:g} is too high: liquidation price {liq:.8g} is already "
                f"reached at the open {bar.open:.8g} after slippage and maintenance margin",
            )
        notional = margin * leverage
        fee = self._fee(notional)
        available = account.free_margin()
        if available < margin + fee:
            return Rejection(
                time, order,
                f"insufficient cash: need {margin + fee:.8g} (margin {margin:.8g} + fee "
                f"{fee:.8g}), have {available:.8g}",
            )
        account.cash -= margin + fee
        position = LeveragedPosition(
            id=account.next_position_id(),
            symbol=order.symbol,
            direction=order.direction,
            quantity=order.quantity if order.quantity is not None else notional / price,
            entry_price=price,
            leverage=leverage,
            margin=margin,
            liquidation_price=liq,
            opened_at=time,
        )
        account.positions[position.id] = position
        kind = FillKind.OPEN_LONG if long else FillKind.OPEN_SHORT
        return Fill(time, kind, order.symbol, position.quantity, price, fee, position_id=position.id)

    def _close(self, account: Account, order: ClosePosition, bar: Candle, time: int) -> Fill | Rejection:
        position = account.positions.get(order.position_id)
        if position is None:
            return Rejection(time, order, f"no open position with id {order.position_id!r}")
        self._check_symbol(position.symbol, bar)
        long = position.direction == Direction.LONG
        price = self._price_receiving(bar.open) if long else self._price_paying(bar.open)
        # Only the market itself (the open) can trigger liquidation; slippage on our own
        # exit just reduces what we get back, floored at zero below.
        liq = position.liquidation_price
        gapped = bar.open <= liq if long else bar.open >= liq
        if gapped and not account.cross_margin:
            return self._liquidate(account, position, time)
        qty = position.quantity if order.quantity is None else order.quantity
        if not _is_positive(qty) or qty > position.quantity * (1 + SELL_ALL_TOLERANCE):
            return Rejection(time, order, f"close quantity must be in (0, {position.quantity:.8g}], got {qty!r}")
        share = min(1.0, qty / position.quantity)
        whole = share >= 1 - SELL_ALL_TOLERANCE
        if whole:
            share, qty = 1.0, position.quantity
        # A partial close returns that share of the margin plus that share of the P&L; the rest
        # stays open with the same entry, leverage and liquidation price.
        pnl = position_pnl(position, price) * share
        if account.cross_margin:  # a loss beyond the margin comes out of the shared cash
            returned = position.margin * share + pnl
            fee = self._fee(qty * price)
        else:
            returned = max(0.0, position.margin * share + pnl)
            # The fee is taken out of what the position returns, never beyond it: the
            # account cannot pay more to close than it gets back.
            fee = min(self._fee(qty * price), returned)
        account.cash += returned - fee
        if whole:
            del account.positions[position.id]
        else:
            account.positions[position.id] = replace(
                position, quantity=position.quantity - qty, margin=position.margin * (1 - share))
        kind = FillKind.CLOSE_LONG if long else FillKind.CLOSE_SHORT
        return Fill(
            time, kind, position.symbol, qty, price, fee,
            realized_pnl=pnl, position_id=position.id,
        )

    # --- helpers ------------------------------------------------------------

    def _liquidate(self, account: Account, position: LeveragedPosition, time: int) -> Fill:
        """Remove `position`; its margin (deducted at open) is lost. Cash is unchanged."""
        del account.positions[position.id]
        return Fill(
            time, FillKind.LIQUIDATION, position.symbol, position.quantity,
            position.liquidation_price, 0.0,
            realized_pnl=-position.margin, position_id=position.id,
        )

    def _price_paying(self, price: float) -> float:
        """Fill price when buying (spot buy, open long, close short)."""
        return price * (1 + self.cost.slippage_bps / 10_000)

    def _price_receiving(self, price: float) -> float:
        """Fill price when selling (spot sell, open short, close long)."""
        return price * (1 - self.cost.slippage_bps / 10_000)

    def _fee(self, notional: float) -> float:
        return notional * self.cost.fee_bps / 10_000

    @staticmethod
    def _check_symbol(symbol: str, bar: Candle) -> None:
        if bar.symbol != symbol:
            raise ValueError(f"bar is for {bar.symbol!r} but the order is for {symbol!r}")
