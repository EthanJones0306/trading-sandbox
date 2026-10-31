"""Broker leveraged positions: open, close, liquidation price and liquidation triggers."""
import math

import pytest

from sandbox.engine import Account, Broker
from sandbox.types import (
    Candle,
    ClosePosition,
    CostModel,
    Direction,
    FillKind,
    OpenPosition,
    Rejection,
)

LONG, SHORT = Direction.LONG, Direction.SHORT
COST = CostModel()  # fee 10 bps, slippage 5 bps, maintenance 0.4%
FREE = CostModel(fee_bps=0, slippage_bps=0, maintenance_rate=0.004)


def bar(symbol="BTC", open_=100.0, high=None, low=None, t=0):
    high = max(open_, high if high is not None else open_)
    low = min(open_, low if low is not None else open_)
    return Candle(symbol, t, open_, high, low, open_, 1.0)


def open_pos(broker, acct, direction=LONG, margin=100.0, leverage=5.0, price=100.0, symbol="BTC"):
    fill = broker.execute(acct, OpenPosition(symbol, direction, margin, leverage), bar(symbol, price), 0)
    return acct.positions[fill.position_id]


# --- opening ---------------------------------------------------------------

def test_open_long_arithmetic():
    acct, broker = Account("a", 1_000), Broker(COST)
    fill = broker.execute(acct, OpenPosition("BTC", LONG, 100, 5), bar(open_=100), 9)
    pos = acct.positions[1]
    assert fill.kind is FillKind.OPEN_LONG and fill.position_id == 1 and fill.time == 9
    assert fill.price == pos.entry_price == pytest.approx(100.05)
    assert fill.quantity == pos.quantity == pytest.approx(500 / 100.05)
    assert fill.fee == pytest.approx(0.5)  # 10 bps of notional 500
    assert fill.realized_pnl == 0
    assert acct.cash == pytest.approx(1_000 - 100 - 0.5)
    assert pos.margin == 100 and pos.leverage == 5 and pos.opened_at == 9
    assert pos.direction is LONG and pos.symbol == "BTC"
    assert pos.liquidation_price == pytest.approx(100.05 * (1 + 0.004 - 0.2))


def test_open_short_arithmetic():
    acct, broker = Account("a", 1_000), Broker(COST)
    fill = broker.execute(acct, OpenPosition("BTC", SHORT, 100, 5), bar(open_=100), 0)
    pos = acct.positions[1]
    assert fill.kind is FillKind.OPEN_SHORT
    assert fill.price == pos.entry_price == pytest.approx(99.95)
    assert pos.quantity == pytest.approx(500 / 99.95)
    assert acct.cash == pytest.approx(899.5)
    assert pos.liquidation_price == pytest.approx(99.95 * (1 - 0.004 + 0.2))


@pytest.mark.parametrize("leverage", [1, 1.5, 2, 5, 10, 25, 100])
@pytest.mark.parametrize("m", [0.0, 0.004, 0.01])
def test_liquidation_price_formula(leverage, m):
    broker = Broker(CostModel(fee_bps=0, slippage_bps=0, maintenance_rate=m))
    acct = Account("a", 1_000)
    if 1 / leverage <= m:  # liquidation price at or past entry: rejected as instantly liquidated
        r = broker.execute(acct, OpenPosition("BTC", LONG, 10, leverage), bar("BTC", 250), 0)
        assert "too high" in r.reason
        return
    long = open_pos(broker, acct, LONG, 10, leverage, 250)
    short = open_pos(broker, acct, SHORT, 10, leverage, 250)
    assert long.liquidation_price == pytest.approx(250 * (1 + m - 1 / leverage))
    assert short.liquidation_price == pytest.approx(250 * (1 - m + 1 / leverage))


def test_leverage_one_long_liquidates_near_zero():
    pos = open_pos(Broker(FREE), Account("a", 1_000), LONG, 100, 1, 100)
    assert pos.liquidation_price == pytest.approx(0.4)


@pytest.mark.parametrize("margin", [0, -5, math.nan, math.inf])
def test_bad_margin_rejected(margin):
    acct = Account("a", 1_000)
    result = Broker(COST).execute(acct, OpenPosition("BTC", LONG, margin), bar(), 0)
    assert isinstance(result, Rejection) and "margin" in result.reason
    assert acct.cash == 1_000 and acct.positions == {} and acct.rejections == [result]


@pytest.mark.parametrize("leverage", [0, 0.99, -2, math.nan, math.inf])
def test_bad_leverage_rejected(leverage):
    acct = Account("a", 1_000)
    result = Broker(COST).execute(acct, OpenPosition("BTC", SHORT, 10, leverage), bar(), 0)
    assert isinstance(result, Rejection) and "leverage" in result.reason
    assert acct.cash == 1_000 and acct.positions == {}


def test_open_needs_cash_for_margin_plus_fee():
    cost = CostModel(fee_bps=100, slippage_bps=0)  # fee = 1% of notional 200 = 2
    short = Account("a", 101.99)
    result = Broker(cost).execute(short, OpenPosition("BTC", LONG, 100, 2), bar(), 0)
    assert isinstance(result, Rejection) and "insufficient cash" in result.reason
    assert short.cash == 101.99 and short.positions == {}

    exact = Account("b", 102)
    fill = Broker(cost).execute(exact, OpenPosition("BTC", LONG, 100, 2), bar(), 0)
    assert fill.kind is FillKind.OPEN_LONG and exact.cash == 0


def test_open_symbol_mismatch_raises():
    with pytest.raises(ValueError):
        Broker(COST).execute(Account("a", 1_000), OpenPosition("BTC", LONG, 10), bar("ETH"), 0)


# --- closing ---------------------------------------------------------------

def test_close_long_at_profit():
    acct, broker = Account("a", 1_000), Broker(COST)
    pos = open_pos(broker, acct, LONG, 100, 5, 100)
    cash_before = acct.cash
    fill = broker.execute(acct, ClosePosition(pos.id), bar(open_=110), 5)
    price = 110 * 0.9995
    pnl = pos.quantity * (price - 100.05)
    fee = pos.quantity * price * 0.001
    assert fill.kind is FillKind.CLOSE_LONG and fill.position_id == pos.id and fill.time == 5
    assert fill.price == pytest.approx(price)
    assert fill.quantity == pos.quantity
    assert fill.realized_pnl == pytest.approx(pnl) and pnl > 0
    assert fill.fee == pytest.approx(fee)
    assert acct.cash == pytest.approx(cash_before + 100 + pnl - fee)
    assert acct.positions == {}


def test_close_short_at_loss():
    acct, broker = Account("a", 1_000), Broker(COST)
    pos = open_pos(broker, acct, SHORT, 100, 5, 100)
    cash_before = acct.cash
    fill = broker.execute(acct, ClosePosition(pos.id), bar(open_=105), 1)
    price = 105 * 1.0005
    pnl = pos.quantity * (99.95 - price)
    fee = pos.quantity * price * 0.001
    assert fill.kind is FillKind.CLOSE_SHORT
    assert fill.price == pytest.approx(price)
    assert fill.realized_pnl == pytest.approx(pnl) and pnl < 0
    assert fill.fee == pytest.approx(fee)
    assert acct.cash == pytest.approx(cash_before + 100 + pnl - fee)


def test_close_at_entry_with_zero_costs_returns_margin():
    acct, broker = Account("a", 1_000), Broker(FREE)
    pos = open_pos(broker, acct, LONG, 100, 10, 100)
    fill = broker.execute(acct, ClosePosition(pos.id), bar(open_=100), 1)
    assert fill.realized_pnl == 0 and fill.fee == 0
    assert acct.cash == 1_000


@pytest.mark.parametrize("direction, gap_open", [(LONG, 70.0), (SHORT, 130.0)])
def test_close_gapped_through_liquidation_is_liquidation(direction, gap_open):
    acct, broker = Account("a", 1_000), Broker(COST)
    pos = open_pos(broker, acct, direction, 100, 5, 100)
    cash_before = acct.cash
    fill = broker.execute(acct, ClosePosition(pos.id), bar(open_=gap_open), 3)
    assert fill.kind is FillKind.LIQUIDATION
    assert fill.price == pos.liquidation_price
    assert fill.fee == 0 and fill.realized_pnl == -100
    assert fill.quantity == pos.quantity and fill.position_id == pos.id and fill.time == 3
    assert acct.cash == cash_before and acct.positions == {}
    assert acct.fills[-1] == fill


@pytest.mark.parametrize("direction", [LONG, SHORT])
def test_close_exactly_at_liquidation_price_is_liquidation(direction):
    acct, broker = Account("a", 1_000), Broker(FREE)
    pos = open_pos(broker, acct, direction, 100, 5, 100)
    fill = broker.execute(acct, ClosePosition(pos.id), bar(open_=pos.liquidation_price), 1)
    assert fill.kind is FillKind.LIQUIDATION


def test_close_slippage_alone_does_not_liquidate():
    # Open is just above the long's liquidation price and only our own slippage pushes the
    # fill below it: the market never reached liquidation, so it is a normal close.
    acct, broker = Account("a", 1_000), Broker(COST)
    pos = open_pos(broker, acct, LONG, 100, 5, 100)
    cash_before = acct.cash
    fill = broker.execute(acct, ClosePosition(pos.id), bar(open_=pos.liquidation_price * 1.0001), 1)
    assert fill.kind is FillKind.CLOSE_LONG
    returned = max(0.0, pos.margin + fill.realized_pnl)
    assert acct.cash == pytest.approx(cash_before + returned - fill.fee)
    assert acct.cash >= cash_before


def test_close_fee_never_exceeds_what_position_returns():
    # 1% fee, 10x long: liq at 90.4. Closing at 90.5 leaves 5 of margin but the fee would be 9.05.
    cost = CostModel(fee_bps=100, slippage_bps=0, maintenance_rate=0.004)
    acct, broker = Account("a", 1_000), Broker(cost)
    pos = open_pos(broker, acct, LONG, 100, 10, 100)
    assert pos.liquidation_price == pytest.approx(90.4)
    cash_before = acct.cash
    fill = broker.execute(acct, ClosePosition(pos.id), bar(open_=90.5), 1)
    assert fill.kind is FillKind.CLOSE_LONG
    assert fill.realized_pnl == pytest.approx(-95)
    assert fill.fee == pytest.approx(5)  # capped: margin + pnl
    assert acct.cash == pytest.approx(cash_before)  # gets back exactly 0
    assert acct.cash >= 0


def test_close_unknown_id_rejected():
    acct = Account("a", 1_000)
    result = Broker(COST).execute(acct, ClosePosition(42), bar(), 0)
    assert isinstance(result, Rejection) and "42" in result.reason
    assert acct.rejections == [result]


def test_close_already_closed_rejected():
    acct, broker = Account("a", 1_000), Broker(COST)
    pos = open_pos(broker, acct)
    broker.execute(acct, ClosePosition(pos.id), bar(), 1)
    cash = acct.cash
    assert isinstance(broker.execute(acct, ClosePosition(pos.id), bar(), 2), Rejection)
    assert acct.cash == cash


def test_close_liquidated_position_rejected():
    acct, broker = Account("a", 1_000), Broker(COST)
    pos = open_pos(broker, acct)
    broker.check_liquidations(acct, {"BTC": bar(low=1)}, 1)
    assert isinstance(broker.execute(acct, ClosePosition(pos.id), bar(), 2), Rejection)


def test_close_other_accounts_position_rejected():
    broker = Broker(COST)
    alice, bob = Account("alice", 1_000), Account("bob", 1_000)
    pos = open_pos(broker, alice)
    result = broker.execute(bob, ClosePosition(pos.id), bar(), 1)
    assert isinstance(result, Rejection)
    assert pos.id in alice.positions and bob.cash == 1_000


def test_close_symbol_mismatch_raises():
    acct, broker = Account("a", 1_000), Broker(COST)
    pos = open_pos(broker, acct)
    with pytest.raises(ValueError):
        broker.execute(acct, ClosePosition(pos.id), bar("ETH"), 1)
    assert pos.id in acct.positions


# --- liquidation checks ----------------------------------------------------

def test_long_liquidated_when_low_touches_price():
    acct, broker = Account("a", 1_000), Broker(FREE)
    pos = open_pos(broker, acct, LONG)
    cash = acct.cash
    fills = broker.check_liquidations(acct, {"BTC": bar(open_=95, low=pos.liquidation_price)}, 8)
    assert len(fills) == 1
    fill = fills[0]
    assert fill.kind is FillKind.LIQUIDATION and fill.time == 8 and fill.symbol == "BTC"
    assert fill.price == pos.liquidation_price and fill.fee == 0
    assert fill.realized_pnl == -pos.margin and fill.quantity == pos.quantity
    assert fill.position_id == pos.id
    assert acct.cash == cash and acct.positions == {} and acct.fills[-1] == fill


def test_short_liquidated_when_high_touches_price():
    acct, broker = Account("a", 1_000), Broker(FREE)
    pos = open_pos(broker, acct, SHORT)
    fills = broker.check_liquidations(acct, {"BTC": bar(open_=105, high=pos.liquidation_price)}, 1)
    assert [f.kind for f in fills] == [FillKind.LIQUIDATION]
    assert acct.positions == {}


@pytest.mark.parametrize("direction", [LONG, SHORT])
def test_no_false_trigger_just_inside_liquidation_price(direction):
    acct, broker = Account("a", 1_000), Broker(FREE)
    pos = open_pos(broker, acct, direction)
    liq = pos.liquidation_price
    if direction is LONG:
        near = bar(open_=100, low=math.nextafter(liq, math.inf))
        far_other_way = bar(open_=100, high=1e6)
    else:
        near = bar(open_=100, high=math.nextafter(liq, 0))
        far_other_way = bar(open_=100, low=1e-6)
    assert broker.check_liquidations(acct, {"BTC": near}, 1) == []
    assert broker.check_liquidations(acct, {"BTC": far_other_way}, 2) == []
    assert pos.id in acct.positions


def test_gap_past_liquidation_still_records_liquidation_price():
    acct, broker = Account("a", 1_000), Broker(FREE)
    pos = open_pos(broker, acct, LONG)
    [fill] = broker.check_liquidations(acct, {"BTC": bar(open_=10)}, 1)
    assert fill.price == pos.liquidation_price and fill.realized_pnl == -100


def test_liquidations_only_for_symbols_with_bars_and_in_id_order():
    acct, broker = Account("a", 10_000), Broker(FREE)
    eth = open_pos(broker, acct, SHORT, symbol="ETH")
    btc_long = open_pos(broker, acct, LONG)
    btc_short = open_pos(broker, acct, SHORT)
    btc_long2 = open_pos(broker, acct, LONG, leverage=2)
    fills = broker.check_liquidations(acct, {"BTC": bar(open_=100, low=50)}, 1)
    assert [f.position_id for f in fills] == [btc_long.id, btc_long2.id]
    assert sorted(acct.positions) == [eth.id, btc_short.id]


def test_check_liquidations_empty():
    acct = Account("a", 1_000)
    assert Broker(COST).check_liquidations(acct, {}, 0) == []
    assert acct.fills == []
