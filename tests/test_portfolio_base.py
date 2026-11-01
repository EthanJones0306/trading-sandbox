"""Independent tests of the weight-strategy pipeline (sandbox/portfolio/base.py, policy.py)."""
import math
from types import SimpleNamespace

import pytest

from sandbox.portfolio import Context, RebalancePolicy, RiskOverlay, WeightStrategy, clean_weights
from sandbox.portfolio.policy import DAY_MS, YEAR_MS
from sandbox.replay import run_backtest
from sandbox.types import Candle, FillKind, MarketOrder, PortfolioView, Side, SpotHolding
from tests.agent_fakes import FakeMarket

START = 1_704_067_200_000
HOUR_MS = 3_600_000


def flat_candles(n, symbols=("A", "B"), step=HOUR_MS, price=100.0):
    return {s: [Candle(s, START + i * step, price, price, price, price, 1.0) for i in range(n)] for s in symbols}


def view(cash, holdings=None, prices=None):
    """Spot portfolio with equity = cash + holdings marked at `prices`."""
    holdings = holdings or {}
    equity = cash + sum(q * prices[s] for s, q in holdings.items())
    return PortfolioView(cash, {s: SpotHolding(s, q, 1.0) for s, q in holdings.items()}, (), equity)


class Scripted(WeightStrategy):
    """Returns `script(ctx)` and records the bar_index of every call."""

    def __init__(self, script, **kwargs):
        super().__init__(**kwargs)
        self.script = script
        self.calls = []

    def target_weights(self, ctx):
        self.calls.append(ctx.bar_index)
        return self.script(ctx)


def run(candles, agent, bars_per_year=8760):
    return run_backtest(candles, [agent], bars_per_year=bars_per_year).agents[0]


# --- clean_weights -----------------------------------------------------------


def test_clean_weights_fills_missing_symbols_with_zero():
    assert clean_weights({"A": 0.25}, ["A", "B"]) == {"A": 0.25, "B": 0.0}
    assert clean_weights({}, ["A"]) == {"A": 0.0}


def test_clean_weights_scales_a_total_above_one_proportionally():
    out = clean_weights({"A": 1.5, "B": 0.5}, ["A", "B", "C"])
    assert out == {"A": pytest.approx(0.75), "B": pytest.approx(0.25), "C": 0.0}


def test_clean_weights_keeps_a_total_of_at_most_one():
    assert clean_weights({"A": 0.6, "B": 0.4}, ["A", "B"]) == {"A": 0.6, "B": 0.4}


@pytest.mark.parametrize("weights", [{"Z": 0.1}, {"A": -0.1}, {"A": math.nan}, {"A": math.inf}, {"A": "x"}])
def test_clean_weights_rejects_bad_weights(weights):
    with pytest.raises(ValueError):
        clean_weights(weights, ["A", "B"])


# --- Context -------------------------------------------------------------------


def test_context_current_weights():
    market = FakeMarket({"A": [50.0, 100.0], "B": [10.0, 20.0]}, 1)
    portfolio = view(500.0, {"A": 2.0, "B": 10.0}, {"A": 100.0, "B": 20.0})  # equity 900
    ctx = Context(market, portfolio, 24.0, 0)
    assert ctx.current_weights() == {"A": pytest.approx(200 / 900), "B": pytest.approx(200 / 900)}
    assert Context(market, view(100.0), 24.0, 0).current_weights() == {"A": 0.0, "B": 0.0}
    broke = PortfolioView(0.0, {"A": SpotHolding("A", 1.0, 1.0)}, (), 0.0)
    assert Context(market, broke, 24.0, 0).current_weights() == {"A": 0.0, "B": 0.0}


# --- Schedule ------------------------------------------------------------------


@pytest.mark.parametrize("every", [1, 5, 24])
def test_target_weights_only_called_on_due_bars(every):
    agent = Scripted(lambda ctx: None, rebalance_every=every)
    run(flat_candles(60), agent)
    # decide runs after bars 0..58; bar 0 has no previous bar to measure the interval from,
    # so bar 1 (the first chance) is due as well as every multiple of `every`.
    assert agent.calls == sorted({1} | {i for i in range(1, 59) if i % every == 0})


def test_first_scheduled_rebalance_is_not_lost():
    agent = Scripted(lambda ctx: {"A": 0.5}, rebalance_every=24)
    result = run(flat_candles(30), agent)
    assert result.fills and result.fills[0].time <= START + 2 * HOUR_MS


def test_context_passed_to_the_strategy():
    seen = []
    agent = Scripted(lambda ctx: seen.append(ctx) or None, rebalance_every=1)
    run(flat_candles(4, step=4 * HOUR_MS), agent)
    assert [c.bar_index for c in seen] == [1, 2]
    assert all(c.bars_per_day == 6.0 for c in seen)
    assert [c.market.time for c in seen] == [START + 4 * HOUR_MS, START + 8 * HOUR_MS]


def test_returning_none_keeps_positions():
    agent = Scripted(lambda ctx: {"A": 0.5} if ctx.bar_index == 1 else None, rebalance_every=1)
    result = run(flat_candles(20), agent)
    assert [(f.kind, f.time) for f in result.fills] == [(FillKind.SPOT_BUY, START + 2 * HOUR_MS)]
    assert len(agent.calls) == 18


# --- min_trade -----------------------------------------------------------------


def decide_at_bar_one(agent, portfolio, closes):
    """Run decide on bars 0 and 1 of `closes`; returns the orders from bar 1."""
    agent.on_start(tuple(closes))
    agent.decide(FakeMarket(closes, 0), portfolio)
    return agent.decide(FakeMarket(closes, 1), portfolio)


@pytest.mark.parametrize("target, trades", [(0.5, False), (0.51, False), (0.49, False), (0.6, True), (0.4, True)])
def test_min_trade_skips_small_changes(target, trades):
    closes = {"A": [100.0, 100.0]}
    portfolio = view(5_000.0, {"A": 50.0}, {"A": 100.0})  # 50% in A
    agent = Scripted(lambda ctx: {"A": target}, rebalance_every=1, min_trade=0.02)
    orders = decide_at_bar_one(agent, portfolio, closes)
    assert bool(orders) is trades
    assert agent.last_targets == {"A": target}


def test_min_trade_zero_trades_any_change():
    closes = {"A": [100.0, 100.0]}
    portfolio = view(5_000.0, {"A": 50.0}, {"A": 100.0})
    agent = Scripted(lambda ctx: {"A": 0.51}, rebalance_every=1, min_trade=0.0)
    orders = decide_at_bar_one(agent, portfolio, closes)
    assert len(orders) == 1 and orders[0].side is Side.BUY


def test_selling_out_ignores_min_trade():
    closes = {"A": [100.0, 100.0]}
    portfolio = view(9_900.0, {"A": 1.0}, {"A": 100.0})  # 1% in A, below min_trade
    agent = Scripted(lambda ctx: {}, rebalance_every=1, min_trade=0.02)
    assert decide_at_bar_one(agent, portfolio, closes) == [MarketOrder("A", Side.SELL, 1.0)]


@pytest.mark.parametrize("kwargs", [{"min_trade": -0.1}, {"min_trade": 1}, {"min_trade": math.nan},
                                    {"cost_rate": -0.1}, {"rebalance_every": 0}, {"rebalance_every": 1.5},
                                    {"max_turnover": 0}, {"max_turnover": math.nan}])
def test_strategy_validation(kwargs):
    with pytest.raises(ValueError):
        Scripted(lambda ctx: None, **kwargs)


# --- max_turnover ---------------------------------------------------------------


def policy_ctx(time, equity=1_000.0):
    return Context(SimpleNamespace(time=time, symbols=("A",)), PortfolioView(equity, {}, (), equity), 24.0, 0)


def test_turnover_budget_blocks_buys_then_frees_up_as_trades_age_out():
    policy = RebalancePolicy(1, max_annual_turnover=1.0)
    orders, prices = [MarketOrder("A", Side.BUY, 6.0)], {"A": 100.0}  # buys 600 / 1000 = 0.6
    t0 = 5 * DAY_MS
    assert policy.approve(orders, prices, policy_ctx(t0)) == orders
    assert policy.used() == pytest.approx(0.6)
    assert policy.approve(orders, prices, policy_ctx(t0 + DAY_MS)) == []
    assert policy.approve(orders, prices, policy_ctx(t0 + YEAR_MS - 1)) == []
    assert policy.approve(orders, prices, policy_ctx(t0 + YEAR_MS)) == orders  # first buy is 365 days old
    assert policy.used() == pytest.approx(0.6)
    assert policy.summary() == {"every": 1, "max_annual_turnover": 1.0, "rebalances": 2, "skipped_for_turnover": 2}


def test_turnover_budget_never_blocks_or_charges_sells():
    policy = RebalancePolicy(1, max_annual_turnover=0.5)
    sell, buy = MarketOrder("A", Side.SELL, 3.0), MarketOrder("B", Side.BUY, 4.0)
    prices = {"A": 100.0, "B": 100.0}  # sell 0.3, buy 0.4 of a 1000 portfolio
    assert policy.approve([sell, buy], prices, policy_ctx(0)) == [sell, buy]
    assert policy.used() == pytest.approx(0.4)  # only the buy is charged
    # the next buy would exceed the budget: it is dropped, the sell still goes ahead
    assert policy.approve([sell, buy], prices, policy_ctx(DAY_MS)) == [sell]
    assert policy.approve([sell], prices, policy_ctx(2 * DAY_MS)) == [sell]
    assert policy.used() == pytest.approx(0.4)
    assert policy.summary()["skipped_for_turnover"] == 1 and policy.summary()["rebalances"] == 3


def test_turnover_is_unlimited_by_default():
    policy = RebalancePolicy(1)
    orders = [MarketOrder("A", Side.SELL, 3.0), MarketOrder("B", Side.BUY, 1.0)]
    for day in range(50):
        assert policy.approve(orders, {"A": 100.0, "B": 200.0}, policy_ctx(day * DAY_MS)) == orders
    assert policy.used() == pytest.approx(50 * 0.2)
    policy.reset()
    assert policy.used() == 0 and policy.summary()["rebalances"] == 0


def test_turnover_budget_end_to_end():
    # Daily bars, flat prices. Buy 90% on odd bars, sell everything on even bars, with a
    # yearly buying budget of 2x: two buys (1.8) fit, the third waits until the first ages
    # out. Sells are never blocked, so the strategy can always get out.
    agent = Scripted(lambda ctx: {"A": 0.9} if ctx.bar_index % 2 else {}, rebalance_every=1, max_turnover=2.0)
    result = run(flat_candles(370, symbols=("A",), step=DAY_MS), agent, bars_per_year=365)
    buys = [(f.time - START) // DAY_MS for f in result.fills if f.kind is FillKind.SPOT_BUY]
    sells = [(f.time - START) // DAY_MS for f in result.fills if f.kind is FillKind.SPOT_SELL]
    assert (buys, sells) == ([2, 4, 368], [3, 5, 369])
    summary = agent.summary()["policy"]
    assert summary["rebalances"] == 6
    assert summary["skipped_for_turnover"] == len(range(5, 366, 2))
    assert result.rejections == [] and result.errors == []


# --- Errors ----------------------------------------------------------------------


def boom(ctx):
    raise RuntimeError("strategy bug")


@pytest.mark.parametrize("script, message", [
    (boom, "strategy bug"),
    (lambda ctx: {"A": -0.5}, "must be a finite number >= 0"),
    (lambda ctx: {"A": math.nan}, "must be a finite number >= 0"),
    (lambda ctx: {"NOPE": 0.5}, "unknown symbol"),
])
def test_strategy_errors_are_recorded_and_the_run_continues(script, message):
    agent = Scripted(script, rebalance_every=5)
    result = run(flat_candles(30), agent)
    assert agent.calls == [1, 5, 10, 15, 20, 25]
    assert len(result.errors) == len(agent.calls)
    assert all(e.startswith("decide@") and message in e for e in result.errors)
    assert result.fills == [] and result.metrics.final_equity == 10_000.0


class BadOverlay(RiskOverlay):
    def apply(self, weights, ctx):
        return {"A": -1.0}


def test_overlay_output_is_validated():
    agent = Scripted(lambda ctx: {"A": 0.5}, rebalance_every=10, overlays=[BadOverlay()])
    result = run(flat_candles(25), agent)
    assert len(result.errors) == 3 and result.fills == []  # bars 1, 10 and 20


# --- Overlays and the force path ---------------------------------------------------


class Halve(RiskOverlay):
    def __init__(self):
        self.seen = []

    def apply(self, weights, ctx):
        self.seen.append(dict(weights))
        return {s: w / 2 for s, w in weights.items()}


def test_overlays_run_in_order_on_cleaned_weights():
    first, second = Halve(), Halve()
    agent = Scripted(lambda ctx: {"A": 1.5, "B": 0.5}, rebalance_every=1, overlays=[first, second])
    decide_at_bar_one(agent, view(10_000.0), {"A": [100.0, 100.0], "B": [100.0, 100.0]})
    assert first.seen == [{"A": 0.75, "B": 0.25}]
    assert second.seen == [{"A": 0.375, "B": 0.125}]
    assert agent.last_targets == {"A": 0.1875, "B": 0.0625}


class ForceAt(RiskOverlay):
    """Forces `weights` on bar_index `at`; counts resets."""

    def __init__(self, at, weights):
        self.at, self.weights, self.resets = at, weights, 0

    def reset(self):
        self.resets += 1

    def force(self, ctx):
        return self.weights if ctx.bar_index == self.at else None


def test_force_trades_on_a_non_due_bar_and_skips_the_strategy():
    overlay = ForceAt(7, {"A": 0.5})
    agent = Scripted(lambda ctx: {"A": 0.0}, rebalance_every=5, overlays=[overlay])
    result = run(flat_candles(12), agent)
    # bar 1 wants no A (no trade needed); bar 8 is the first bar after the forced bar 7
    assert agent.calls == [1, 5, 8, 10]
    assert [(f.kind, f.time) for f in result.fills] == [(FillKind.SPOT_BUY, START + 8 * HOUR_MS),
                                                        (FillKind.SPOT_SELL, START + 9 * HOUR_MS)]
    assert overlay.resets == 1


def test_force_ignores_min_trade_and_turnover_budget():
    closes = {"A": [100.0, 100.0]}
    portfolio = view(5_000.0, {"A": 50.0}, {"A": 100.0})  # 50% in A
    agent = Scripted(lambda ctx: None, rebalance_every=1000, min_trade=0.5, max_turnover=1e-9,
                     overlays=[ForceAt(1, {"A": 0.51})])
    orders = decide_at_bar_one(agent, portfolio, closes)
    assert len(orders) == 1 and orders[0].side is Side.BUY
    assert agent.calls == []
    assert agent.policy.used() > 0  # forced trades still count toward the turnover budget


def test_on_start_resets_policy_and_overlays():
    overlay = ForceAt(-1, None)
    agent = Scripted(lambda ctx: {"A": 0.9} if ctx.bar_index % 2 else {}, rebalance_every=1,
                     max_turnover=1.0, overlays=[overlay])
    candles = flat_candles(10, symbols=("A",), step=DAY_MS)
    first = run(candles, agent, bars_per_year=365)
    second = run(candles, agent, bars_per_year=365)
    assert first.fills == second.fills and first.equity_curve == second.equity_curve
    assert overlay.resets == 2
    assert agent.summary()["policy"]["rebalances"] == 2  # buy 0.9, then the (uncharged) sell
    assert agent.summary()["overlays"] == [{"type": "ForceAt"}]
