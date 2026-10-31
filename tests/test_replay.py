import json

import pytest

from sandbox.data import bars_per_year, generate_gbm
from sandbox.replay import ReplaySnapshot, run_backtest
from sandbox.types import (
    Agent,
    Candle,
    ClosePosition,
    CostModel,
    Direction,
    FillKind,
    MarketOrder,
    OpenPosition,
    Side,
)

BPY = bars_per_year("1h")
FREE = CostModel(fee_bps=0, slippage_bps=0)


def candles(n=50, symbols=("AAA", "BBB"), seed=1):
    return generate_gbm(list(symbols), n, "1h", seed=seed)


class Idle(Agent):
    def decide(self, market, portfolio):
        return []


class Recorder(Agent):
    """Records what it was shown at every decision."""

    def __init__(self):
        super().__init__()
        self.seen = []

    def decide(self, market, portfolio):
        full = market.history("AAA")
        self.seen.append((market.time, len(full), full[-1].open_time, market.price("AAA"), full[-1].close))
        return []


class BuyOnceThenHold(Agent):
    def __init__(self, qty=1.0, name=None):
        super().__init__(name)
        self.qty = qty
        self.done = False
        self.fills = []

    def decide(self, market, portfolio):
        if self.done:
            return []
        self.done = True
        return [MarketOrder("AAA", Side.BUY, self.qty)]

    def on_fill(self, fill):
        self.fills.append(fill)


class Crashy(Agent):
    def decide(self, market, portfolio):
        raise RuntimeError("boom")


def test_agent_never_sees_the_future():
    data = candles(30)
    rec = Recorder()
    run_backtest(data, [rec], bars_per_year=BPY)
    times = [c.open_time for c in data["AAA"]]
    # decides after every bar except the last
    assert len(rec.seen) == len(times) - 1
    for i, (t, length, last_time, price, last_close) in enumerate(rec.seen):
        assert t == times[i]
        assert length == i + 1
        assert last_time == times[i]
        assert price == last_close == data["AAA"][i].close


def test_snapshot_lookback_and_errors():
    data = candles(10)
    snap = ReplaySnapshot(data, ("AAA", "BBB"), 4)
    assert [c.open_time for c in snap.history("AAA", 3)] == [c.open_time for c in data["AAA"][2:5]]
    assert len(snap.history("AAA", 100)) == 5
    assert snap.history("AAA", 0) == ()
    with pytest.raises(ValueError):
        snap.history("AAA", -1)
    with pytest.raises(KeyError, match="Unknown symbol"):
        snap.price("ZZZ")


def test_orders_fill_at_next_bar_open_with_slippage_and_fees():
    data = candles(10)
    cost = CostModel(fee_bps=10, slippage_bps=5)
    agent = BuyOnceThenHold(qty=2.0)
    result = run_backtest(data, [agent], bars_per_year=BPY, cost=cost, starting_cash=10_000)
    (fill,) = result.agents[0].fills
    bar1 = data["AAA"][1]
    expected_price = bar1.open * (1 + 5 / 10_000)
    assert fill.kind == FillKind.SPOT_BUY
    assert fill.time == bar1.open_time
    assert fill.price == pytest.approx(expected_price)
    assert fill.fee == pytest.approx(2.0 * expected_price * 10 / 10_000)
    assert agent.fills == [fill]  # on_fill callback fired


def test_equity_curve_shape_and_marking():
    data = candles(20)
    result = run_backtest(data, [BuyOnceThenHold(qty=1.0)], bars_per_year=BPY, cost=FREE, starting_cash=1_000)
    curve = result.agents[0].equity_curve
    assert [t for t, _ in curve] == [c.open_time for c in data["AAA"]]
    assert curve[0][1] == 1_000  # nothing has traded at bar 0
    fill_price = data["AAA"][1].open
    for i in range(1, 20):
        expected = 1_000 - fill_price + data["AAA"][i].close
        assert curve[i][1] == pytest.approx(expected)


def test_orders_after_final_bar_are_dropped():
    class BuyLate(Agent):
        def decide(self, market, portfolio):
            return [MarketOrder("AAA", Side.BUY, 0.1)]

    data = candles(5)
    result = run_backtest(data, [BuyLate()], bars_per_year=BPY)
    # decides on bars 0..3, fills on bars 1..4: four fills, nothing from bar 4
    assert len(result.agents[0].fills) == 4


def test_broken_agent_is_isolated():
    data = candles(20)
    good = BuyOnceThenHold(name="good")
    result = run_backtest(data, [Crashy(), good], bars_per_year=BPY)
    crashy, good_result = result.agents
    assert len(crashy.errors) == 19 and "boom" in crashy.errors[0]
    assert crashy.metrics.final_equity == 10_000
    assert good_result.errors == [] and len(good_result.fills) == 1


def test_bad_return_values_are_reported_not_fatal():
    class Sloppy(Agent):
        def decide(self, market, portfolio):
            return [MarketOrder("AAA", Side.BUY, 0.01), "not an order"]

    class NotAList(Agent):
        def decide(self, market, portfolio):
            return MarketOrder("AAA", Side.BUY, 0.01)

    result = run_backtest(candles(5), [Sloppy(), NotAList()], bars_per_year=BPY)
    sloppy, notalist = result.agents
    assert len(sloppy.fills) == 4 and len(sloppy.errors) == 4
    assert notalist.fills == [] and "expected a list" in notalist.errors[0]


def test_unknown_symbol_and_unknown_position_are_rejected():
    class Bad(Agent):
        def __init__(self):
            super().__init__()
            self.rejects = []

        def decide(self, market, portfolio):
            if market.time == market.history("AAA")[0].open_time:
                return [MarketOrder("ZZZ", Side.BUY, 1), ClosePosition(99)]
            return []

        def on_reject(self, r):
            self.rejects.append(r)

    agent = Bad()
    result = run_backtest(candles(5), [agent], bars_per_year=BPY)
    reasons = [r.reason for r in result.agents[0].rejections]
    assert len(reasons) == 2 and "ZZZ" in reasons[0] and "99" in reasons[1]
    assert len(agent.rejects) == 2


def test_leveraged_round_trip_through_runner():
    class OpenThenClose(Agent):
        def __init__(self):
            super().__init__()
            self.step = 0

        def decide(self, market, portfolio):
            self.step += 1
            if self.step == 1:
                return [OpenPosition("BBB", Direction.LONG, margin=1_000, leverage=3)]
            if self.step == 3 and portfolio.positions:
                return [ClosePosition(portfolio.positions[0].id)]
            return []

    data = candles(10, seed=3)
    result = run_backtest(data, [OpenThenClose()], bars_per_year=BPY, cost=FREE, starting_cash=10_000)
    kinds = [f.kind for f in result.agents[0].fills]
    assert kinds[0] == FillKind.OPEN_LONG
    if kinds[-1] == FillKind.CLOSE_LONG:
        entry, exit_ = data["BBB"][1].open, data["BBB"][3].open
        qty = 3_000 / entry
        assert result.agents[0].metrics.final_equity == pytest.approx(10_000 + qty * (exit_ - entry))


def test_liquidation_happens_inside_the_runner():
    t0 = 1_700_000_000_000
    h = 3_600_000
    rows = [(100, 101, 99, 100), (100, 101, 99, 100), (100, 100, 40, 50), (50, 51, 49, 50)]
    data = {"AAA": [Candle("AAA", t0 + i * h, o, hi, lo, c, 1.0) for i, (o, hi, lo, c) in enumerate(rows)]}

    class Levered(Agent):
        def __init__(self):
            super().__init__()
            self.sent = False

        def decide(self, market, portfolio):
            if self.sent:
                return []
            self.sent = True
            return [OpenPosition("AAA", Direction.LONG, margin=1_000, leverage=5)]

    result = run_backtest(data, [Levered()], bars_per_year=BPY, cost=FREE, starting_cash=10_000)
    kinds = [f.kind for f in result.agents[0].fills]
    assert kinds == [FillKind.OPEN_LONG, FillKind.LIQUIDATION]
    assert result.agents[0].fills[1].time == t0 + 2 * h
    assert result.agents[0].metrics.final_equity == pytest.approx(9_000)


def test_validation_errors():
    data = candles(10)
    with pytest.raises(ValueError, match="unique"):
        run_backtest(data, [Idle(), Idle()], bars_per_year=BPY)
    with pytest.raises(ValueError, match="No agents"):
        run_backtest(data, [], bars_per_year=BPY)
    with pytest.raises(ValueError, match="No candles"):
        run_backtest({}, [Idle()], bars_per_year=BPY)
    with pytest.raises(ValueError, match="at least 2"):
        run_backtest({"AAA": data["AAA"][:1]}, [Idle()], bars_per_year=BPY)
    misaligned = {"AAA": data["AAA"], "BBB": data["BBB"][1:] + data["BBB"][:1]}
    with pytest.raises(ValueError, match="align"):
        run_backtest(misaligned, [Idle()], bars_per_year=BPY)
    with pytest.raises(ValueError, match="different symbol"):
        run_backtest({"AAA": data["BBB"]}, [Idle()], bars_per_year=BPY)
    t0, h = 1_700_000_000_000, 3_600_000
    for bad in [(0, 1, 0, 1), (10, 9, 8, 9.5), (10, 11, 10.5, 10.6), (float("nan"), 11, 9, 10)]:
        rows = [Candle("AAA", t0, 10, 11, 9, 10, 1), Candle("AAA", t0 + h, *bad, 1)]
        with pytest.raises(ValueError, match="invalid prices"):
            run_backtest({"AAA": rows}, [Idle()], bars_per_year=BPY)


def test_deterministic_and_json_serialisable():
    from sandbox.agents import REGISTRY

    data = candles(300, seed=7)
    a = run_backtest(data, [f() for f in REGISTRY.values()], bars_per_year=BPY).to_dict()
    b = run_backtest(data, [f() for f in REGISTRY.values()], bars_per_year=BPY).to_dict()
    assert a == b
    assert json.loads(json.dumps(a)) == a


def test_leaderboard_sorted_by_final_equity():
    data = candles(200, seed=2)
    from sandbox.agents import REGISTRY

    result = run_backtest(data, [f() for f in REGISTRY.values()], bars_per_year=BPY)
    finals = [r.metrics.final_equity for r in result.leaderboard()]
    assert finals == sorted(finals, reverse=True)
