"""Account: construction, position ids, equity and read-only views."""
import math

import pytest

from sandbox.engine import Account, Broker
from sandbox.types import (
    Candle,
    CostModel,
    Direction,
    MarketOrder,
    OpenPosition,
    Side,
    SpotHolding,
)

FREE = CostModel(fee_bps=0, slippage_bps=0, maintenance_rate=0.004)


def bar(symbol="BTC", open_=100.0, high=None, low=None, close=None, t=0):
    def default(x):
        return open_ if x is None else x

    return Candle(symbol, t, open_, default(high), default(low), default(close), 1.0)


@pytest.mark.parametrize("cash", [0, -1, math.nan, math.inf])
def test_starting_cash_must_be_positive_and_finite(cash):
    with pytest.raises(ValueError):
        Account("a", cash)


def test_new_account_state():
    acct = Account("alice", 1000.0)
    assert acct.name == "alice"
    assert acct.starting_cash == acct.cash == 1000.0
    assert acct.holdings == {} and acct.positions == {}
    assert acct.fills == [] and acct.rejections == []
    assert acct.equity({}) == 1000.0


def test_position_ids_are_sequential_per_account():
    a, b = Account("a", 1), Account("b", 1)
    assert [a.next_position_id() for _ in range(3)] == [1, 2, 3]
    assert b.next_position_id() == 1


def test_broker_assigns_ids_per_account():
    broker = Broker(FREE)
    a, b = Account("a", 1000), Account("b", 1000)
    open_long = OpenPosition("BTC", Direction.LONG, 10)
    ids_a = [broker.execute(a, open_long, bar(), 0).position_id for _ in range(2)]
    ids_b = [broker.execute(b, open_long, bar(), 0).position_id]
    assert ids_a == [1, 2] and ids_b == [1]


def test_rejected_open_does_not_consume_an_id():
    broker = Broker(FREE)
    acct = Account("a", 1000)
    broker.execute(acct, OpenPosition("BTC", Direction.LONG, -1), bar(), 0)
    assert broker.execute(acct, OpenPosition("BTC", Direction.LONG, 10), bar(), 0).position_id == 1


def test_equity_marks_spot_and_positions():
    broker = Broker(FREE)
    acct = Account("a", 1000)
    broker.execute(acct, MarketOrder("BTC", Side.BUY, 2), bar(open_=100), 0)  # cash 800
    broker.execute(acct, OpenPosition("ETH", Direction.LONG, 100, 2), bar("ETH", 50), 0)  # qty 4
    broker.execute(acct, OpenPosition("ETH", Direction.SHORT, 100, 5), bar("ETH", 50), 0)  # qty 10
    assert acct.cash == 600
    # spot 2*110; long 100 + 4*(60-50) = 140; short 100 + 10*(50-60) = 0
    assert acct.equity({"BTC": 110, "ETH": 60}) == pytest.approx(600 + 220 + 140 + 0)


def test_equity_floors_each_position_at_zero():
    broker = Broker(FREE)
    acct = Account("a", 1000)
    broker.execute(acct, OpenPosition("ETH", Direction.SHORT, 100, 5), bar("ETH", 50), 0)
    # pnl at 100 = 10*(50-100) = -500 -> contributes 0, not -400
    assert acct.equity({"ETH": 100}) == 900


def test_equity_missing_price_raises_clear_keyerror():
    broker = Broker(FREE)
    acct = Account("a", 1000)
    broker.execute(acct, MarketOrder("BTC", Side.BUY, 1), bar(), 0)
    with pytest.raises(KeyError, match="BTC"):
        acct.equity({})
    broker.execute(acct, OpenPosition("ETH", Direction.LONG, 10), bar("ETH"), 0)
    with pytest.raises(KeyError, match="ETH"):
        acct.equity({"BTC": 100})


def test_equity_ignores_unneeded_prices():
    assert Account("a", 50).equity({"BTC": 1.0}) == 50


def test_view_is_a_snapshot():
    broker = Broker(FREE)
    acct = Account("a", 1000)
    broker.execute(acct, MarketOrder("BTC", Side.BUY, 1), bar(), 0)
    broker.execute(acct, OpenPosition("BTC", Direction.LONG, 10), bar(), 0)
    broker.execute(acct, OpenPosition("BTC", Direction.SHORT, 10), bar(), 0)
    view = acct.view({"BTC": 100})
    assert view.cash == acct.cash == 880
    assert view.equity == acct.equity({"BTC": 100}) == 1000
    assert dict(view.holdings) == {"BTC": SpotHolding("BTC", 1, 100)}
    assert [p.id for p in view.positions] == [1, 2]
    assert isinstance(view.positions, tuple)

    # Later account changes do not leak into an earlier view.
    broker.execute(acct, MarketOrder("BTC", Side.BUY, 1), bar(), 0)
    assert view.holdings["BTC"].quantity == 1
    assert len(view.positions) == 2


def test_view_cannot_mutate_account():
    acct = Account("a", 1000)
    Broker(FREE).execute(acct, MarketOrder("BTC", Side.BUY, 1), bar(), 0)
    view = acct.view({"BTC": 100})
    with pytest.raises(TypeError):
        view.holdings["ETH"] = SpotHolding("ETH", 1, 1)  # type: ignore[index]
    with pytest.raises(TypeError):
        del view.holdings["BTC"]  # type: ignore[attr-defined]
    with pytest.raises(AttributeError):
        view.cash = 0  # type: ignore[misc]
    with pytest.raises(AttributeError):
        view.holdings["BTC"].quantity = 99  # type: ignore[misc]
    assert acct.holdings == {"BTC": SpotHolding("BTC", 1, 100)} and acct.cash == 900


def test_view_positions_sorted_by_id():
    broker = Broker(FREE)
    acct = Account("a", 1000)
    for _ in range(3):
        broker.execute(acct, OpenPosition("BTC", Direction.LONG, 10), bar(), 0)
    # Rebuild the dict in reverse insertion order; view must still sort by id.
    acct.positions = dict(reversed(list(acct.positions.items())))
    assert [p.id for p in acct.view({"BTC": 100}).positions] == [1, 2, 3]
