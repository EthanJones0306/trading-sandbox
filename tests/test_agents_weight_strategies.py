import inspect
import math

import pytest

from sandbox.agents import (
    REGISTRY,
    BollingerReversion,
    DualMomentum,
    InverseVol,
    MACDTrend,
    RSIReversion,
    SMATrend,
    make_agent,
)
from sandbox.data import generate_gbm
from sandbox.data.intervals import bars_per_year
from sandbox.portfolio.base import Context, RiskOverlay, WeightStrategy
from sandbox.replay import run_backtest
from tests.agent_fakes import FakeMarket, portfolio

STRATEGIES = {
    "dual_momentum": DualMomentum,
    "inverse_vol": InverseVol,
    "sma_trend": SMATrend,
    "rsi_reversion": RSIReversion,
    "bollinger_reversion": BollingerReversion,
    "macd_trend": MACDTrend,
}
HOUR_MS = 3_600_000
BPY = bars_per_year("1h")


def ctx_at(closes, index=None, bars_per_day=1.0):
    """Context after bar `index` (default: the last) of hand-built closes."""
    if index is None:
        index = len(next(iter(closes.values()))) - 1
    return Context(FakeMarket(closes, index), portfolio(10_000.0), bars_per_day, bar_index=0)


def weights_over(strategy, closes, indexes):
    """target_weights at each index in turn, on one strategy instance (state carries over)."""
    return [strategy.target_weights(ctx_at(closes, i)) for i in indexes]


# --- DualMomentum ----------------------------------------------------------------

MOMENTUM = {"A": [100, 100, 120], "B": [100, 100, 110], "C": [100, 100, 90]}


def test_dual_momentum_holds_top_k_positive():
    assert DualMomentum(lookback_days=2, top_k=2).target_weights(ctx_at(MOMENTUM)) == {"A": 0.5, "B": 0.5, "C": 0.0}
    assert DualMomentum(lookback_days=2, top_k=1).target_weights(ctx_at(MOMENTUM)) == {"A": 1.0, "B": 0.0, "C": 0.0}


def test_dual_momentum_absolute_filter_leaves_cash():
    closes = {"A": [100, 100, 120], "B": [100, 100, 95], "C": [100, 100, 90]}
    assert DualMomentum(lookback_days=2, top_k=2).target_weights(ctx_at(closes)) == {"A": 0.5, "B": 0.0, "C": 0.0}
    falling = {"A": [100, 100, 99], "B": [100, 100, 95]}
    assert DualMomentum(lookback_days=2).target_weights(ctx_at(falling)) == {"A": 0.0, "B": 0.0}


def test_dual_momentum_ties_keep_symbol_order():
    closes = {"A": [100, 110], "B": [100, 110]}
    assert DualMomentum(lookback_days=1, top_k=1).target_weights(ctx_at(closes)) == {"A": 1.0, "B": 0.0}


def test_dual_momentum_warmup():
    assert DualMomentum(lookback_days=2).target_weights(ctx_at(MOMENTUM, index=1)) is None


def test_daily_sampling_ignores_bars_between_days():
    # Hourly bars: only bars 0, 24 and 48 are daily closes; the rest would flip the ranking.
    a = [1000.0] * 49
    b = [1.0] * 49
    a[0], a[24], a[48] = 100.0, 100.0, 120.0
    b[0], b[24], b[48] = 100.0, 100.0, 90.0
    closes = {"A": a, "B": b}
    strategy = DualMomentum(lookback_days=2, top_k=1)
    assert strategy.target_weights(ctx_at(closes, bars_per_day=24)) == {"A": 1.0, "B": 0.0}
    assert strategy.target_weights(ctx_at(closes, index=47, bars_per_day=24)) is None


# --- InverseVol ------------------------------------------------------------------

def test_inverse_vol_weights_by_inverse_volatility():
    closes = {
        "A": [math.exp(x) for x in (0.0, 0.1, 0.3)],  # log returns 0.1, 0.2
        "B": [math.exp(x) for x in (0.0, 0.2, 0.6)],  # 0.2, 0.4: twice A's volatility
        "C": [5.0, 5.0, 5.0],  # zero volatility: skipped
    }
    weights = InverseVol(lookback_days=2).target_weights(ctx_at(closes))
    assert weights == pytest.approx({"A": 2 / 3, "B": 1 / 3, "C": 0.0})


def test_inverse_vol_all_flat_is_cash_and_warmup_is_none():
    flat = {"A": [5.0, 5.0, 5.0], "B": [2.0, 2.0, 2.0]}
    assert InverseVol(lookback_days=2).target_weights(ctx_at(flat)) == {"A": 0.0, "B": 0.0}
    assert InverseVol(lookback_days=2).target_weights(ctx_at(flat, index=1)) is None


# --- SMATrend --------------------------------------------------------------------

def test_sma_trend_holds_symbols_in_uptrend():
    closes = {"A": [1, 2, 3], "B": [3, 2, 1], "C": [2, 2, 2]}  # fast 2.5 > 2; 1.5 < 2; equal
    weights = SMATrend(fast_days=2, slow_days=3).target_weights(ctx_at(closes))
    assert weights == pytest.approx({"A": 1 / 3, "B": 0.0, "C": 0.0})
    assert SMATrend(fast_days=2, slow_days=3).target_weights(ctx_at(closes, index=1)) is None


# --- MACDTrend -------------------------------------------------------------------

def test_macd_trend_holds_while_macd_above_signal():
    closes = {"A": [3, 6, 9, 12], "B": [12, 9, 6, 3], "C": [5, 5, 5, 5]}
    weights = MACDTrend(fast_days=1, slow_days=2, signal_days=2).target_weights(ctx_at(closes))
    assert weights == pytest.approx({"A": 1 / 3, "B": 0.0, "C": 0.0})
    assert MACDTrend(fast_days=1, slow_days=2, signal_days=2).target_weights(ctx_at(closes, index=2)) is None


# --- RSIReversion ------------------------------------------------------------------

# RSI(2) over closes 2..6 of A: 0 (enter), 50 (hold), 100 (exit), 50 (stay out), 0 (enter).
RSI_CLOSES = {"A": [10, 9, 8, 9, 10, 9, 8], "B": [5] * 7}  # B is flat: RSI 50, never trades


def test_rsi_reversion_hysteresis():
    strategy = RSIReversion(period_days=2, entry=35, exit=60)
    got = weights_over(strategy, RSI_CLOSES, range(1, 7))
    assert got[0] is None
    assert [w["A"] for w in got[1:]] == [0.5, 0.5, 0.0, 0.0, 0.5]
    assert all(w["B"] == 0.0 for w in got[1:])


def test_rsi_reversion_reset_clears_state():
    strategy = RSIReversion(period_days=2, entry=35, exit=60)
    assert strategy.target_weights(ctx_at(RSI_CLOSES, 2))["A"] == 0.5
    strategy.reset()
    assert strategy.target_weights(ctx_at(RSI_CLOSES, 3))["A"] == 0.0  # RSI 50: no new entry


# --- BollingerReversion ------------------------------------------------------------

# Windows of 4 with 1 stdev bands, at closes 3..6 of A:
#   [10,10,10,6]: 6 < lower 7.27 -> enter;  [10,10,6,8]: 8 between lower and mid 8.5 -> hold
#   [10,6,8,10]: 10 > mid 8.5 -> exit;      [6,8,10,8]: 8 = mid, above lower -> stay out
BOLLINGER_CLOSES = {"A": [10, 10, 10, 6, 8, 10, 8], "B": [5] * 7}


def test_bollinger_reversion_hysteresis():
    strategy = BollingerReversion(window_days=4, n_std=1.0)
    got = weights_over(strategy, BOLLINGER_CLOSES, range(2, 7))
    assert got[0] is None
    assert [w["A"] for w in got[1:]] == [0.5, 0.5, 0.0, 0.0]
    assert all(w["B"] == 0.0 for w in got[1:])


def test_bollinger_reversion_reset_clears_state():
    strategy = BollingerReversion(window_days=4, n_std=1.0)
    assert strategy.target_weights(ctx_at(BOLLINGER_CLOSES, 3))["A"] == 0.5
    strategy.reset()
    assert strategy.target_weights(ctx_at(BOLLINGER_CLOSES, 4))["A"] == 0.0


def test_on_start_resets_stateful_strategies():
    for strategy, closes, index in (
        (RSIReversion(period_days=2), RSI_CLOSES, 2),
        (BollingerReversion(window_days=4, n_std=1.0), BOLLINGER_CLOSES, 3),
    ):
        strategy.target_weights(ctx_at(closes, index))
        strategy.on_start(tuple(closes))
        assert strategy.target_weights(ctx_at(closes, index + 1))["A"] == 0.0


# --- lookback and validation ------------------------------------------------------------

@pytest.mark.parametrize(
    "strategy, bars",
    [
        (DualMomentum(), 30 * 24 + 1),
        (InverseVol(), 30 * 24 + 1),
        (SMATrend(), 49 * 24 + 1),
        (RSIReversion(), 14 * 24 + 1),
        (BollingerReversion(), 19 * 24 + 1),
        (MACDTrend(), 34 * 24 + 1),
    ],
)
def test_fetches_minimum_lookback(strategy, bars):
    closes = {s: [100.0 + i % 7 for i in range(2000)] for s in ("A", "B")}
    ctx = ctx_at(closes, bars_per_day=24)
    assert strategy.target_weights(ctx) is not None
    assert set(ctx.market.lookbacks) == {bars}


@pytest.mark.parametrize(
    "build",
    [
        lambda: DualMomentum(lookback_days=0),
        lambda: DualMomentum(lookback_days=1.5),
        lambda: DualMomentum(top_k=0),
        lambda: InverseVol(lookback_days=1),
        lambda: SMATrend(fast_days=50, slow_days=20),
        lambda: SMATrend(fast_days=20, slow_days=20),
        lambda: SMATrend(fast_days=0, slow_days=20),
        lambda: RSIReversion(period_days=0),
        lambda: RSIReversion(entry=60, exit=35),
        lambda: RSIReversion(entry=0),
        lambda: RSIReversion(exit=100),
        lambda: RSIReversion(entry=float("nan")),
        lambda: BollingerReversion(window_days=1),
        lambda: BollingerReversion(n_std=0),
        lambda: BollingerReversion(n_std=float("inf")),
        lambda: MACDTrend(fast_days=26, slow_days=12),
        lambda: MACDTrend(signal_days=0),
        lambda: DualMomentum(min_trade=1.5),  # WeightStrategy's own validation
        lambda: SMATrend(rebalance_every=0),
    ],
)
def test_bad_parameters_raise(build):
    with pytest.raises(ValueError):
        build()


class MarkerOverlay(RiskOverlay):
    pass


@pytest.mark.parametrize("cls", STRATEGIES.values())
def test_forwards_weight_strategy_settings(cls):
    overlay = MarkerOverlay()
    agent = cls(rebalance_every=12, min_trade=0.05, max_turnover=4.0, overlays=[overlay], cost_rate=0.002, name="x")
    assert (agent.policy.every, agent.policy.max_annual_turnover) == (12, 4.0)
    assert (agent.min_trade, agent.cost_rate, agent.name) == (0.05, 0.002, "x")
    assert agent.overlays == [overlay]


@pytest.mark.parametrize("cls", STRATEGIES.values())
def test_accepts_every_weight_strategy_setting(cls):
    pytest.importorskip("sandbox.portfolio.risk")
    agent = cls(
        rebalance_every=12, min_trade=0.05, max_turnover=4.0, target_vol=0.5, vol_lookback_days=20,
        risk_parity=True, risk_lookback_days=20, max_weight=0.5, max_drawdown=0.3, cooldown_days=3,
        overlays=[MarkerOverlay()], cost_rate=0.002, name="x",
    )
    assert len(agent.overlays) == 5


# --- make_agent ----------------------------------------------------------------------------

def test_registry_has_new_strategies():
    for key, cls in STRATEGIES.items():
        assert REGISTRY[key] is cls
        agent = make_agent(key)
        assert type(agent) is cls and agent.name == cls.__name__


def test_make_agent_own_and_base_params():
    agent = make_agent("sma_trend:min_trade=0.05,slow_days=60,rebalance_every=12")
    assert (agent.fast_days, agent.slow_days, agent.policy.every, agent.min_trade) == (20, 60, 12, 0.05)
    assert agent.name == "SMATrend(slow_days=60,rebalance_every=12,min_trade=0.05)"


def test_make_agent_risk_params():
    pytest.importorskip("sandbox.portfolio.risk")
    agent = make_agent("dual_momentum:top_k=1,max_drawdown=0.2,target_vol=0.6")
    assert agent.top_k == 1 and len(agent.overlays) == 2
    assert agent.name == "DualMomentum(top_k=1,target_vol=0.6,max_drawdown=0.2)"
    assert len(make_agent("inverse_vol:risk_parity=1").overlays) == 1
    assert make_agent("inverse_vol:risk_parity=0").overlays == []


def test_make_agent_unknown_param_lists_own_and_base_params():
    with pytest.raises(ValueError) as error:
        make_agent("dual_momentum:topk=1")
    message = str(error.value)
    valid = message.split("valid parameters: ")[1].split(";")[0].split(", ")
    # cost_rate is not a spec parameter: the CLI sets it from the run's costs
    base = [p for p in inspect.signature(WeightStrategy).parameters if p not in ("overlays", "name", "cost_rate")]
    assert valid == ["lookback_days", "top_k", *base]


@pytest.mark.parametrize(
    "spec",
    [
        "dual_momentum:overlays=1",
        "dual_momentum:name=1",
        "dual_momentum:kwargs=1",
        "dual_momentum:top_k=0",
        "dual_momentum:top_k=1.5",
        "inverse_vol:rebalance_every=0",
        "inverse_vol:rebalance_every=1.5",
        "inverse_vol:min_trade=2",
        "rsi_reversion:entry=70",
        "sma_crossover:min_trade=0.1",  # baseline agents take no WeightStrategy settings
    ],
)
def test_make_agent_rejects_bad_params(spec):
    with pytest.raises(ValueError):
        make_agent(spec)


# --- end to end ---------------------------------------------------------------------------

def record_targets(agent):
    """Wrap agent.target_weights to log (bar_index, weights) for every call."""
    calls = []
    original = agent.target_weights

    def wrapper(ctx):
        weights = original(ctx)
        calls.append((ctx.bar_index, weights))
        return weights

    agent.target_weights = wrapper
    return calls


def weight_cap(agent, n_symbols):
    """Largest weight a strategy may give one symbol."""
    if isinstance(agent, DualMomentum):
        return 1.0 / agent.top_k
    if isinstance(agent, InverseVol):
        return 1.0
    return 1.0 / n_symbols


@pytest.mark.parametrize("key", STRATEGIES)
def test_end_to_end_on_synthetic_data(key):
    symbols = ("AAA", "BBB", "CCC")
    total_fills = 0
    for seed in (0, 1, 2, 3):
        data = generate_gbm(symbols, 2000, "1h", seed=seed)
        t0 = data["AAA"][0].open_time
        agent = make_agent(key)
        calls = record_targets(agent)
        result = run_backtest(data, [agent], bars_per_year=BPY)
        (run,) = result.agents
        assert run.rejections == [] and run.errors == []
        assert calls and all(index % 24 == 0 or index == 1 for index, _ in calls)
        assert any(w is not None for _, w in calls)
        cap = weight_cap(agent, len(symbols))
        for _, weights in calls:
            if weights is not None:
                assert set(weights) == set(symbols)
                assert all(0.0 <= w <= cap + 1e-12 for w in weights.values())
                assert sum(weights.values()) <= 1.0 + 1e-9
        assert all((f.time - t0) // HOUR_MS % 24 == 1 for f in run.fills)  # decided at bar 24k, filled next open
        total_fills += len(run.fills)

        again = run_backtest(data, [agent], bars_per_year=BPY).to_dict()  # same instance: on_start resets it
        fresh = run_backtest(data, [make_agent(key)], bars_per_year=BPY).to_dict()
        assert again == fresh == result.to_dict()
    assert total_fills > 0


@pytest.mark.parametrize("key", STRATEGIES)
def test_no_lookahead(key):
    data = generate_gbm(("AAA", "BBB", "CCC"), 2000, "1h", seed=5)
    k = 1700
    cutoff = data["AAA"][k].open_time
    full = run_backtest(data, [make_agent(key)], bars_per_year=BPY).agents[0]
    short = run_backtest({s: bars[:k] for s, bars in data.items()}, [make_agent(key)], bars_per_year=BPY).agents[0]
    assert short.fills  # the comparison below covers real trades
    assert [f for f in full.fills if f.time < cutoff] == short.fills
    assert full.equity_curve[:k] == short.equity_curve
