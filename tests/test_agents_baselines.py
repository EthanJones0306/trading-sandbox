import pytest

from sandbox.agents import BuyAndHold, MeanReversion, RandomAgent, SMACrossover
from sandbox.agents._sizing import (
    buy_order,
    buy_quantity,
    cash_per_unheld_symbol,
    sell_all_order,
)
from sandbox.types import MarketOrder, Side
from tests.agent_fakes import FakeMarket, portfolio, replay


def buy(symbol, quantity):
    return MarketOrder(symbol, Side.BUY, quantity)


def sell(symbol, quantity):
    return MarketOrder(symbol, Side.SELL, quantity)


def active_bars(decisions):
    return [i for i, orders in enumerate(decisions) if orders]


# --- sizing ------------------------------------------------------------------

def test_buy_quantity_leaves_one_percent_headroom():
    assert buy_quantity(1000.0, 10.0) == pytest.approx(99.0)
    assert buy_quantity(1000.0, 10.0, buffer=0.0) == pytest.approx(100.0)


@pytest.mark.parametrize("cash, price", [(1000.0, 0.0), (1000.0, -5.0), (0.0, 10.0), (-1.0, 10.0), (1e-9, 10.0)])
def test_buy_quantity_is_zero_for_bad_price_or_tiny_amount(cash, price):
    assert buy_quantity(cash, price) == 0.0


@pytest.mark.parametrize("buffer", [-0.01, 1.0, 1.5])
def test_buy_quantity_rejects_bad_buffer(buffer):
    with pytest.raises(ValueError):
        buy_quantity(1000.0, 10.0, buffer=buffer)


def test_order_builders():
    assert buy_order("A", 0.0, 10.0) is None
    assert buy_order("A", 100.0, 10.0) == buy("A", pytest.approx(9.9))
    assert sell_all_order(portfolio(0.0), "A") is None
    assert sell_all_order(portfolio(0.0, {"A": 2.5}), "A") == sell("A", 2.5)
    assert cash_per_unheld_symbol(portfolio(900.0, {"A": 1.0}), ("A", "B", "C")) == 450.0
    assert cash_per_unheld_symbol(portfolio(900.0, {"A": 1.0}), ("A",)) == 0.0


# --- BuyAndHold ----------------------------------------------------------------

def test_buy_and_hold_splits_cash_equally_on_first_bar():
    market = FakeMarket({"A": [10.0], "B": [50.0]}, index=0)
    orders = BuyAndHold().decide(market, portfolio(1000.0))
    assert orders == [buy("A", pytest.approx(49.5)), buy("B", pytest.approx(9.9))]
    spent = sum(o.quantity * market.price(o.symbol) for o in orders)
    assert spent == pytest.approx(1000.0 * 0.99)


def test_buy_and_hold_buys_once_and_only_once():
    closes = {"A": [10.0] * 10, "B": [50.0] * 10}
    agent = BuyAndHold()
    decisions = replay(agent, closes, cash=1000.0)  # replay also asserts no overspend
    assert active_bars(decisions) == [0]
    assert len(decisions[0]) == 2
    # on_start resets it for a fresh run
    assert active_bars(replay(agent, closes, cash=1000.0)) == [0]


def test_buy_and_hold_does_not_retry_when_first_bar_had_no_cash():
    agent = BuyAndHold()
    market = FakeMarket({"A": [10.0, 10.0]}, index=0)
    assert agent.decide(market, portfolio(0.0)) == []
    assert agent.decide(FakeMarket({"A": [10.0, 10.0]}, index=1), portfolio(1000.0)) == []


def test_buy_and_hold_name():
    assert BuyAndHold().name == "BuyAndHold"
    assert BuyAndHold(name="bh").name == "bh"


# --- RandomAgent -----------------------------------------------------------------

RANDOM_CLOSES = {s: [100.0 + (i % 7) for i in range(300)] for s in ("A", "B", "C")}


def test_random_agent_is_deterministic_by_seed():
    first = replay(RandomAgent(seed=7, trade_prob=0.3), RANDOM_CLOSES, cash=10_000.0)
    second = replay(RandomAgent(seed=7, trade_prob=0.3), RANDOM_CLOSES, cash=10_000.0)
    other = replay(RandomAgent(seed=8, trade_prob=0.3), RANDOM_CLOSES, cash=10_000.0)
    assert first == second
    assert first != other


def test_random_agent_on_start_restarts_its_sequence():
    agent = RandomAgent(seed=3, trade_prob=0.3)
    assert replay(agent, RANDOM_CLOSES, 10_000.0) == replay(agent, RANDOM_CLOSES, 10_000.0)


def test_random_agent_buys_and_sells_without_overselling():
    # replay fails the test on any oversell or overspend
    decisions = replay(RandomAgent(seed=1, trade_prob=0.3), RANDOM_CLOSES, cash=10_000.0)
    orders = [o for bar in decisions for o in bar]
    assert any(o.side is Side.BUY for o in orders)
    assert any(o.side is Side.SELL for o in orders)


def test_random_agent_sells_exactly_its_holding():
    agent = RandomAgent(seed=0, trade_prob=1.0)
    market = FakeMarket({s: [100.0] for s in "ABCDEFGH"}, index=0)
    orders = agent.decide(market, portfolio(0.0, {s: 1.25 for s in "ABCDEFGH"}))
    sells = [o for o in orders if o.side is Side.SELL]
    assert sells and all(o.quantity == 1.25 for o in sells)


def test_random_agent_buys_ten_percent_of_remaining_cash():
    agent = RandomAgent(seed=0, trade_prob=1.0)
    market = FakeMarket({s: [100.0] for s in "ABCDEFGH"}, index=0)
    buys = [o for o in agent.decide(market, portfolio(1000.0)) if o.side is Side.BUY]
    assert len(buys) >= 2
    expected = [1000.0 * 0.9**k * 0.1 * 0.99 / 100.0 for k in range(len(buys))]
    assert [o.quantity for o in buys] == pytest.approx(expected)


def test_random_agent_with_zero_probability_never_trades():
    decisions = replay(RandomAgent(trade_prob=0.0), RANDOM_CLOSES, cash=10_000.0)
    assert active_bars(decisions) == []


@pytest.mark.parametrize("kwargs", [{"trade_prob": -0.1}, {"trade_prob": 1.1}, {"seed": 1.5}])
def test_random_agent_validates_params(kwargs):
    with pytest.raises(ValueError):
        RandomAgent(**kwargs)


# --- SMACrossover ----------------------------------------------------------------

def test_sma_crossover_trades_exactly_on_cross_bars():
    #        0     1     2     3     4     5     6     7    8    9
    closes = [10.0, 10.0, 10.0, 10.0, 13.0, 13.0, 13.0, 5.0, 5.0, 5.0]
    # bar 4: fast 10 -> 11.5 rises above slow 10 -> 11 (cross up)
    # bar 6: fast == slow == 13 (touch, no cross); bar 7: fast 9 < slow 10.33 (cross down)
    decisions = replay(SMACrossover(fast=2, slow=3), {"A": closes}, cash=1000.0)
    assert active_bars(decisions) == [4, 7]
    bought = decisions[4][0]
    assert bought == buy("A", pytest.approx(1000.0 * 0.99 / 13.0))
    assert decisions[7] == [sell("A", bought.quantity)]


def test_sma_crossover_waits_for_slow_plus_one_bars():
    # Fast is above slow from bar 2, but the cross itself happened before
    # slow + 1 = 4 bars existed, so it is never acted on.
    closes = [10.0, 10.0, 13.0, 13.0, 13.0, 13.0]
    assert active_bars(replay(SMACrossover(fast=2, slow=3), {"A": closes}, 1000.0)) == []
    # A cross on the very first eligible bar (index 3) does trigger.
    closes = [10.0, 10.0, 10.0, 13.0, 13.0]
    assert active_bars(replay(SMACrossover(fast=2, slow=3), {"A": closes}, 1000.0)) == [3]


def test_sma_crossover_requests_minimum_lookback():
    market = FakeMarket({"A": [10.0] * 10, "B": [10.0] * 10}, index=9)
    SMACrossover(fast=2, slow=3).decide(market, portfolio(1000.0))
    assert market.lookbacks == [4, 4]


def test_sma_crossover_splits_cash_across_unheld_symbols():
    cross_up = [10.0, 10.0, 10.0, 13.0]
    flat = [10.0, 10.0, 10.0, 10.0]
    market = FakeMarket({"A": cross_up, "B": cross_up, "C": flat}, index=3)
    orders = SMACrossover(fast=2, slow=3).decide(market, portfolio(900.0, {"A": 1.0}))
    # A is held (no buy); B gets cash / 2 unheld symbols (B, C)
    assert orders == [buy("B", pytest.approx(450.0 * 0.99 / 13.0))]


def test_sma_crossover_does_not_sell_what_it_does_not_hold():
    market = FakeMarket({"A": [13.0, 13.0, 13.0, 5.0]}, index=3)  # cross down
    assert SMACrossover(fast=2, slow=3).decide(market, portfolio(1000.0)) == []


@pytest.mark.parametrize("fast, slow", [(3, 3), (5, 3), (0, 3), (2, 2.5), (True, 3)])
def test_sma_crossover_validates_windows(fast, slow):
    with pytest.raises(ValueError):
        SMACrossover(fast=fast, slow=slow)


# --- MeanReversion ---------------------------------------------------------------

def mean_reversion_decide(agent, closes, cash=1000.0, holdings=None):
    market = FakeMarket({"A": closes}, index=len(closes) - 1)
    return agent.decide(market, portfolio(cash, holdings))


def test_mean_reversion_enters_at_exactly_entry_z():
    # window 2: [10, 8] has mean 9, population stdev 1, so z = -1 exactly
    agent = MeanReversion(window=2, entry_z=-1.0, exit_z=1.0)
    assert mean_reversion_decide(agent, [10.0, 8.0]) == [buy("A", pytest.approx(990.0 / 8.0))]
    stricter = MeanReversion(window=2, entry_z=-1.01, exit_z=1.0)
    assert mean_reversion_decide(stricter, [10.0, 8.0]) == []


def test_mean_reversion_exits_at_exactly_exit_z():
    agent = MeanReversion(window=2, entry_z=-1.0, exit_z=1.0)
    assert mean_reversion_decide(agent, [8.0, 10.0], holdings={"A": 3.0}) == [sell("A", 3.0)]
    stricter = MeanReversion(window=2, entry_z=-1.0, exit_z=1.01)
    assert mean_reversion_decide(stricter, [8.0, 10.0], holdings={"A": 3.0}) == []


def test_mean_reversion_ignores_signals_that_do_not_apply():
    agent = MeanReversion(window=2, entry_z=-1.0, exit_z=1.0)
    # already holding: no second entry; not holding: nothing to exit
    assert mean_reversion_decide(agent, [10.0, 8.0], holdings={"A": 3.0}) == []
    assert mean_reversion_decide(agent, [8.0, 10.0]) == []


def test_mean_reversion_uses_population_stdev():
    # [10, 10, 10, 6]: mean 9, population stdev sqrt(3) -> z = -1.732 (sample stdev gives -1.5)
    closes = [10.0, 10.0, 10.0, 6.0]
    assert mean_reversion_decide(MeanReversion(window=4, entry_z=-1.7), closes) != []
    assert mean_reversion_decide(MeanReversion(window=4, entry_z=-1.75), closes) == []


def test_mean_reversion_skips_zero_stdev_and_warmup():
    agent = MeanReversion(window=4, entry_z=-1.0, exit_z=0.0)
    assert mean_reversion_decide(agent, [10.0] * 4, holdings={"A": 1.0}) == []
    assert mean_reversion_decide(agent, [10.0, 10.0, 6.0]) == []  # only 3 of 4 bars


def test_mean_reversion_round_trip_and_lookback():
    closes = [10.0, 10.0, 10.0, 10.0, 6.0, 7.0, 11.0, 11.0]
    # bar 4: z = -1.73 -> buy; bar 5: [10,10,6,7] z = -0.70 -> hold; bar 6: [10,6,7,11] z = 1.21 -> sell
    decisions = replay(MeanReversion(window=4, entry_z=-1.5, exit_z=0.0), {"A": closes}, 1000.0)
    assert active_bars(decisions) == [4, 6]
    assert decisions[6] == [sell("A", decisions[4][0].quantity)]
    market = FakeMarket({"A": closes}, index=7)
    MeanReversion(window=4).decide(market, portfolio(1000.0))
    assert market.lookbacks == [4]


@pytest.mark.parametrize(
    "kwargs", [{"window": 1}, {"window": 2.0}, {"entry_z": 0.0, "exit_z": 0.0}, {"entry_z": 1.0}]
)
def test_mean_reversion_validates_params(kwargs):
    with pytest.raises(ValueError):
        MeanReversion(**kwargs)
