"""Broker spot trading: exact cash/fee/slippage arithmetic and every rejection path."""
import math

import pytest

from sandbox.engine import Account, Broker
from sandbox.types import Candle, CostModel, FillKind, MarketOrder, Rejection, Side, SpotHolding

# Default costs: fee 10 bps, slippage 5 bps.
COST = CostModel()


def bar(symbol="BTC", open_=100.0, t=0):
    return Candle(symbol, t, open_, open_, open_, open_, 1.0)


def buy(qty, symbol="BTC"):
    return MarketOrder(symbol, Side.BUY, qty)


def sell(qty, symbol="BTC"):
    return MarketOrder(symbol, Side.SELL, qty)


def snapshot(acct):
    return acct.cash, dict(acct.holdings), dict(acct.positions), list(acct.fills)


def test_buy_arithmetic():
    acct, broker = Account("a", 10_000), Broker(COST)
    fill = broker.execute(acct, buy(2), bar(open_=100), 7)
    assert fill.kind is FillKind.SPOT_BUY
    assert fill.time == 7 and fill.symbol == "BTC" and fill.quantity == 2
    assert fill.price == pytest.approx(100.05)
    assert fill.fee == pytest.approx(0.2001)
    assert fill.realized_pnl == 0 and fill.position_id is None
    assert acct.cash == pytest.approx(10_000 - 200.1 - 0.2001)
    assert acct.holdings["BTC"].quantity == 2
    assert acct.holdings["BTC"].avg_price == pytest.approx(100.05)
    assert acct.fills == [fill]


def test_average_cost_across_buys_excludes_fees():
    acct, broker = Account("a", 10_000), Broker(COST)
    broker.execute(acct, buy(2), bar(open_=100), 0)  # 2 @ 100.05
    broker.execute(acct, buy(1), bar(open_=200), 1)  # 1 @ 200.10
    held = acct.holdings["BTC"]
    assert held.quantity == 3
    assert held.avg_price == pytest.approx((2 * 100.05 + 200.1) / 3)  # 133.4
    assert acct.cash == pytest.approx(10_000 - 400.2 - 0.4002)


def test_partial_sell_arithmetic_keeps_avg_price():
    acct, broker = Account("a", 10_000), Broker(COST)
    broker.execute(acct, buy(2), bar(open_=100), 0)
    broker.execute(acct, buy(1), bar(open_=200), 1)
    cash_before = acct.cash
    fill = broker.execute(acct, sell(1.5), bar(open_=150), 2)
    assert fill.kind is FillKind.SPOT_SELL
    assert fill.price == pytest.approx(149.925)
    assert fill.fee == pytest.approx(1.5 * 149.925 * 0.001)
    assert fill.realized_pnl == pytest.approx(1.5 * (149.925 - 133.4))
    assert acct.cash == pytest.approx(cash_before + 1.5 * 149.925 * 0.999)
    assert acct.holdings["BTC"].quantity == pytest.approx(1.5)
    assert acct.holdings["BTC"].avg_price == pytest.approx(133.4)


def test_full_sell_removes_holding():
    acct, broker = Account("a", 1_000), Broker(COST)
    broker.execute(acct, buy(2), bar(open_=100), 0)
    fill = broker.execute(acct, sell(2), bar(open_=90), 1)
    assert "BTC" not in acct.holdings
    assert fill.quantity == 2
    assert fill.realized_pnl == pytest.approx(2 * (90 * 0.9995 - 100.05))
    expected = 1_000 - 200.1 * 1.001 + 2 * 89.955 * 0.999
    assert acct.cash == pytest.approx(expected)


def test_sell_everything_despite_float_noise():
    acct, broker = Account("a", 1_000), Broker(CostModel(0, 0))
    broker.execute(acct, buy(0.1), bar(), 0)
    broker.execute(acct, buy(0.2), bar(), 0)
    assert acct.holdings["BTC"].quantity != 0.3  # 0.30000000000000004
    fill = broker.execute(acct, sell(0.3), bar(), 1)
    assert fill.kind is FillKind.SPOT_SELL
    assert fill.quantity == pytest.approx(0.3)
    assert "BTC" not in acct.holdings
    assert acct.cash == pytest.approx(1_000)


@pytest.mark.parametrize("qty", [1 + 5e-10, 1 - 5e-10])
def test_sell_within_tolerance_sells_exact_holding(qty):
    acct, broker = Account("a", 1_000), Broker(CostModel(0, 0))
    broker.execute(acct, buy(1), bar(), 0)
    fill = broker.execute(acct, sell(qty), bar(), 1)
    assert fill.quantity == 1
    assert "BTC" not in acct.holdings
    assert acct.cash == 1_000


def test_sell_beyond_tolerance_is_rejected():
    acct, broker = Account("a", 1_000), Broker(CostModel(0, 0))
    broker.execute(acct, buy(1), bar(), 0)
    result = broker.execute(acct, sell(1 + 1e-8), bar(), 1)
    assert isinstance(result, Rejection)
    assert acct.holdings["BTC"].quantity == 1


def test_buy_needs_cash_for_fee_too():
    cost = CostModel(fee_bps=100, slippage_bps=0)  # 1% fee
    short = Account("a", 85.0)  # covers under 90% of notional 100 + fee 1.0
    result = Broker(cost).execute(short, buy(1), bar(open_=100), 3)
    assert isinstance(result, Rejection)
    assert result.time == 3 and result.order == buy(1)
    assert "insufficient cash" in result.reason
    assert short.cash == 85.0 and short.holdings == {} and short.fills == []
    assert short.rejections == [result]

    exact = Account("b", 101)
    fill = Broker(cost).execute(exact, buy(1), bar(open_=100), 3)
    assert fill.kind is FillKind.SPOT_BUY and exact.cash == 0


def test_slightly_short_buy_fills_what_the_cash_covers():
    # Sized at yesterday's close, the open gapped up: buy as much as the cash pays for.
    cost = CostModel(fee_bps=100, slippage_bps=0)
    acct = Account("a", 100.5)  # 1 unit costs 101 with the fee
    fill = Broker(cost).execute(acct, buy(1), bar(open_=100), 3)
    assert fill.kind is FillKind.SPOT_BUY
    assert fill.quantity == pytest.approx(100.5 / 101) and fill.fee == pytest.approx(fill.quantity)
    assert 0 <= acct.cash < 1e-9 and acct.rejections == []
    assert acct.holdings["BTC"].quantity == fill.quantity


def test_buy_slippage_counts_toward_cash_check():
    acct = Account("a", 100)  # enough at 100, not at 100 * 1.0005: fills a little under 1
    fill = Broker(CostModel(fee_bps=0, slippage_bps=5)).execute(acct, buy(1), bar(), 0)
    assert fill.quantity == pytest.approx(100 / (100 * 1.0005)) and acct.cash >= 0


@pytest.mark.parametrize("qty", [0, -1, math.nan, math.inf, -math.inf])
@pytest.mark.parametrize("side", [Side.BUY, Side.SELL])
def test_bad_quantity_rejected(side, qty):
    acct, broker = Account("a", 1_000), Broker(COST)
    broker.execute(acct, buy(1), bar(), 0)
    before = snapshot(acct)
    result = broker.execute(acct, MarketOrder("BTC", side, qty), bar(), 1)
    assert isinstance(result, Rejection)
    assert "quantity" in result.reason
    assert snapshot(acct) == before


def test_oversell_rejected():
    acct, broker = Account("a", 1_000), Broker(COST)
    broker.execute(acct, buy(1), bar(), 0)
    before = snapshot(acct)
    result = broker.execute(acct, sell(1.5), bar(), 1)
    assert isinstance(result, Rejection) and "only" in result.reason
    assert snapshot(acct) == before


def test_sell_without_holding_rejected():
    acct = Account("a", 1_000)
    result = Broker(COST).execute(acct, sell(1), bar(), 0)
    assert isinstance(result, Rejection) and "no BTC holding" in result.reason
    assert acct.cash == 1_000


def test_sell_after_full_sell_rejected():
    acct, broker = Account("a", 1_000), Broker(COST)
    broker.execute(acct, buy(1), bar(), 0)
    broker.execute(acct, sell(1), bar(), 1)
    assert isinstance(broker.execute(acct, sell(1), bar(), 2), Rejection)


def test_holdings_are_per_symbol():
    acct, broker = Account("a", 1_000), Broker(CostModel(0, 0))
    broker.execute(acct, buy(1, "BTC"), bar("BTC", 100), 0)
    broker.execute(acct, buy(2, "ETH"), bar("ETH", 10), 0)
    assert acct.holdings == {"BTC": SpotHolding("BTC", 1, 100), "ETH": SpotHolding("ETH", 2, 10)}
    assert isinstance(broker.execute(acct, sell(2, "BTC"), bar("BTC", 100), 1), Rejection)


def test_symbol_mismatch_raises():
    acct = Account("a", 1_000)
    with pytest.raises(ValueError, match="ETH"):
        Broker(COST).execute(acct, buy(1), bar("ETH"), 0)
    assert acct.fills == [] and acct.rejections == []


def test_non_order_raises_typeerror():
    with pytest.raises(TypeError):
        Broker(COST).execute(Account("a", 1_000), "buy BTC", bar(), 0)  # type: ignore[arg-type]
