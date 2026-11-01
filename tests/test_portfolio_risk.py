import json
import math
from types import SimpleNamespace

import pytest

from sandbox.data import bars_per_year, generate_gbm
from sandbox.portfolio import Context, WeightStrategy, build_overlays
from sandbox.portfolio.policy import DAY_MS
from sandbox.portfolio.risk import (
    DrawdownBreaker,
    PositionCap,
    RiskParity,
    VolTarget,
    annualization,
    covariance,
    erc_weights,
    log_returns,
    portfolio_vol,
)
from sandbox.replay import run_backtest
from sandbox.types import Candle, FillKind, PortfolioView
from tests.agent_fakes import FakeMarket

HOUR_MS = 3_600_000
BPY = bars_per_year("1h")


def closes_from_returns(returns, start=100.0):
    closes = [start]
    for r in returns:
        closes.append(closes[-1] * math.exp(r))
    return closes


def ctx_for(closes, bars_per_day=1.0, index=None, equity=10_000.0):
    """Context after bar `index` (default: the last one) of hand-built close series."""
    n = len(next(iter(closes.values())))
    market = FakeMarket(closes, n - 1 if index is None else index)
    view = PortfolioView(cash=equity, holdings={}, positions=(), equity=equity)
    return Context(market, view, bars_per_day, 0)


def risk_contributions(weights, cov):
    n = len(weights)
    return [weights[i] * sum(cov[i][j] * weights[j] for j in range(n)) for i in range(n)]


# --- Helpers ---------------------------------------------------------------


def test_log_returns_uses_the_last_n_bars():
    ctx = ctx_for({"A": [1.0, 100.0, 110.0, 99.0]})
    assert log_returns(ctx, "A", 2) == pytest.approx([math.log(1.1), math.log(0.9)], rel=1e-12)
    assert log_returns(ctx, "A", 3)[0] == pytest.approx(math.log(100.0), rel=1e-12)


def test_log_returns_none_without_enough_history():
    ctx = ctx_for({"A": [100.0, 110.0, 99.0]})
    assert log_returns(ctx, "A", 3) is None
    assert log_returns(ctx, "A", 0) == []
    with pytest.raises(ValueError):
        log_returns(ctx, "A", -1)


def test_covariance_matches_hand_computation():
    # A: returns 0.1, -0.2, 0.05 (mean -1/60); B: 0, 0.1, -0.1 (mean 0). The first close
    # of each series is outside the 3-bar window and must be ignored.
    a = [7.0] + closes_from_returns([0.1, -0.2, 0.05])
    b = [3.0] + closes_from_returns([0.0, 0.1, -0.1], start=50.0)
    cov = covariance(ctx_for({"A": a, "B": b}), ["A", "B"], lookback_days=3)
    # var A = (sum r^2 - n mean^2) / 2 = (0.0525 - 3 * (0.05/3)^2) / 2
    var_a = (0.0525 - 3 * (0.05 / 3) ** 2) / 2
    # cov AB = sum (rA - mean A) * rB / 2 = (0.1 * (-0.2 + 1/60) - 0.1 * (0.05 + 1/60)) / 2
    cov_ab = (0.1 * (-0.2 + 1 / 60) - 0.1 * (0.05 + 1 / 60)) / 2
    var_b = 0.02 / 2
    expected = [[var_a, cov_ab], [cov_ab, var_b]]
    for row, want in zip(cov, expected):
        assert row == pytest.approx(want, rel=1e-9)
    assert cov_ab == pytest.approx(-0.0125)


def test_covariance_window_is_lookback_days_times_bars_per_day():
    market = FakeMarket({"A": closes_from_returns([0.01, -0.01] * 30)}, 60)
    ctx = Context(market, PortfolioView(1.0, {}, (), 1.0), 24.0, 0)
    assert covariance(ctx, ["A"], 2) is not None
    assert market.lookbacks[-1] == 49  # round(2 * 24) returns need 49 closes
    assert covariance(ctx, ["A"], 2.5) is not None  # 60 returns: exactly the 61 closes there are
    assert covariance(ctx, ["A"], 2.55) is None  # round(61.2) = 61 returns need 62 closes


def test_covariance_none_when_history_short_or_too_few_returns():
    ctx = ctx_for({"A": [100.0, 101.0, 102.0], "B": [100.0, 99.0, 98.0]})
    assert covariance(ctx, ["A", "B"], 2) is not None
    assert covariance(ctx, ["A", "B"], 3) is None
    assert covariance(ctx, ["A"], 1) is None  # one return has no sample variance
    assert covariance(ctx_for({"A": [100.0, 101.0]}, index=0), ["A"], 1) is None


def test_annualization_and_portfolio_vol():
    ctx = ctx_for({"A": [1.0, 1.0]}, bars_per_day=24.0)
    assert annualization(ctx) == 365 * 24
    cov = [[0.04, 0.01], [0.01, 0.09]]
    w = {"A": 0.5, "B": 0.25, "C": 0.25}
    variance = 0.25 * 0.04 + 2 * 0.5 * 0.25 * 0.01 + 0.0625 * 0.09
    assert portfolio_vol(w, ["A", "B"], cov, 10.0) == pytest.approx(math.sqrt(variance * 10.0))
    assert portfolio_vol({"A": 0.0}, ["A"], [[0.04]], 10.0) == 0.0


# --- PositionCap -----------------------------------------------------------


def test_position_cap_clips_and_leaves_the_excess_in_cash():
    cap = PositionCap(0.3)
    out = cap.apply({"A": 0.6, "B": 0.2, "C": 0.0}, ctx_for({"A": [1.0]}))
    assert out == {"A": 0.3, "B": 0.2, "C": 0.0}
    assert cap.summary() == {"max_weight": 0.3}


@pytest.mark.parametrize("bad", [0, -0.1, 1.01, math.nan, math.inf])
def test_position_cap_validation(bad):
    with pytest.raises(ValueError):
        PositionCap(bad)
    PositionCap(1)


# --- VolTarget -------------------------------------------------------------

# Alternating +r, -r returns over a 4-bar window: mean 0, sample variance 4 r^2 / 3.
def alternating(r, n=4):
    return closes_from_returns([r if i % 2 == 0 else -r for i in range(n)])


def yearly_vol(r, bars_per_day=1.0):
    return math.sqrt(4 * r * r / 3 * 365 * bars_per_day)


def test_vol_target_scales_down_in_high_vol():
    overlay = VolTarget(0.5, lookback_days=4)
    ctx = ctx_for({"A": alternating(0.05), "B": alternating(0.05)})
    out = overlay.apply({"A": 0.5, "B": 0.0}, ctx)
    vol = 0.5 * yearly_vol(0.05)
    assert vol > 0.5
    assert out == {"A": pytest.approx(0.5 * 0.5 / vol), "B": 0.0}
    s = overlay.summary()
    assert s["last_vol"] == pytest.approx(vol)
    assert s["last_scale"] == pytest.approx(0.5 / vol)
    assert (s["scaled_down"], s["scaled_up"]) == (1, 0)


def test_vol_target_scales_up_but_never_above_a_total_of_one():
    overlay = VolTarget(0.5, lookback_days=4)
    ctx = ctx_for({"A": alternating(0.001), "B": alternating(0.002)})
    out = overlay.apply({"A": 0.3, "B": 0.1}, ctx)
    assert out == {"A": pytest.approx(0.75), "B": pytest.approx(0.25)}
    assert overlay.summary()["last_scale"] == pytest.approx(2.5)
    assert (overlay.scaled_down, overlay.scaled_up) == (0, 1)


def test_vol_target_scales_up_to_the_target_when_it_fits():
    # Perfectly correlated assets: vol = 0.2 * yearly_vol(0.002); the scale to the target
    # stays under the 1 / 0.2 = 5 cap on the total.
    overlay = VolTarget(0.04, lookback_days=4)
    ctx = ctx_for({"A": alternating(0.002), "B": alternating(0.002)})
    out = overlay.apply({"A": 0.1, "B": 0.1}, ctx)
    scale = 0.04 / (0.2 * yearly_vol(0.002))
    assert 1 < scale < 5
    assert out == {"A": pytest.approx(0.1 * scale), "B": pytest.approx(0.1 * scale)}


def test_vol_target_ignores_zero_weight_assets():
    overlay = VolTarget(0.5, lookback_days=4)
    wild = ctx_for({"A": alternating(0.05), "B": alternating(0.5)})
    alone = ctx_for({"A": alternating(0.05)})
    assert overlay.apply({"A": 0.5, "B": 0.0}, wild)["A"] == pytest.approx(overlay.apply({"A": 0.5}, alone)["A"])


def test_vol_target_unchanged_without_history_weights_or_vol():
    overlay = VolTarget(0.5, lookback_days=4)
    w = {"A": 0.4}
    assert overlay.apply(dict(w), ctx_for({"A": alternating(0.05)}, index=3)) == w
    assert overlay.apply({"A": 0.0}, ctx_for({"A": alternating(0.05)})) == {"A": 0.0}
    assert overlay.apply(dict(w), ctx_for({"A": [100.0] * 5})) == w
    assert overlay.summary()["last_vol"] is None
    assert overlay.scaled_down == overlay.scaled_up == 0


def test_vol_target_reset_and_validation():
    overlay = VolTarget(0.5, lookback_days=4)
    overlay.apply({"A": 0.5}, ctx_for({"A": alternating(0.05)}))
    overlay.reset()
    assert overlay.summary() == {
        "target_vol": 0.5, "lookback_days": 4, "last_vol": None, "last_scale": None,
        "scaled_down": 0, "scaled_up": 0,
    }
    for bad in (0, -1, math.nan, math.inf):
        with pytest.raises(ValueError):
            VolTarget(bad)
        with pytest.raises(ValueError):
            VolTarget(0.5, lookback_days=bad)


# --- RiskParity ------------------------------------------------------------


def test_erc_weights_diagonal_is_inverse_vol():
    w = erc_weights([[0.04, 0, 0], [0, 0.01, 0], [0, 0, 0.0025]])
    assert w == pytest.approx([5 / 35, 10 / 35, 20 / 35], rel=1e-12)


@pytest.mark.parametrize("corr", [
    [[1, 0.8, 0.3], [0.8, 1, 0.5], [0.3, 0.5, 1]],
    [[1, 0.95, 0.9], [0.95, 1, 0.92], [0.9, 0.92, 1]],
    [[1, -0.6, 0.2], [-0.6, 1, -0.4], [0.2, -0.4, 1]],
])
def test_erc_weights_equalize_risk_contributions(corr):
    vols = [0.1, 0.2, 0.3]
    cov = [[corr[i][j] * vols[i] * vols[j] for j in range(3)] for i in range(3)]
    w = erc_weights(cov)
    assert sum(w) == pytest.approx(1.0, rel=1e-12)
    assert all(x > 0 for x in w)
    rc = risk_contributions(w, cov)
    mean = sum(rc) / 3
    assert max(abs(x - mean) for x in rc) <= 1e-6 * mean


def test_risk_parity_diagonal_sample_covariance_gives_inverse_vol_and_keeps_total():
    # A: +a,-a,+a,-a; B: +b,+b,-b,-b -> zero sample covariance, vols proportional to a and b.
    a, b = 0.01, 0.02
    closes = {
        "A": closes_from_returns([a, -a, a, -a]),
        "B": closes_from_returns([b, b, -b, -b]),
        "C": closes_from_returns([0.3, -0.3, 0.3, -0.3]),
    }
    overlay = RiskParity(lookback_days=4)
    out = overlay.apply({"A": 0.3, "B": 0.3, "C": 0.0}, ctx_for(closes))
    assert out == {"A": pytest.approx(0.4), "B": pytest.approx(0.2), "C": 0.0}
    assert overlay.summary() == {"lookback_days": 4, "applied": 1, "not_converged": 0}


def test_risk_parity_correlated_assets_get_equal_risk_contributions():
    data = generate_gbm(["X", "Y"], 200, "1h", seed=7)
    x = [c.close for c in data["X"]]
    y = [c.close for c in data["Y"]]
    closes = {"A": x, "B": [xi**0.7 * yi**0.3 for xi, yi in zip(x, y)], "C": y}
    ctx = ctx_for(closes, bars_per_day=24.0)
    out = RiskParity(lookback_days=5).apply({"A": 0.2, "B": 0.4, "C": 0.2}, ctx)
    assert sum(out.values()) == pytest.approx(0.8)
    cov = covariance(ctx, ["A", "B", "C"], 5)
    assert cov[0][1] > 0.5 * math.sqrt(cov[0][0] * cov[1][1])  # really correlated
    rc = risk_contributions([out[s] for s in "ABC"], cov)
    mean = sum(rc) / 3
    assert max(abs(r - mean) for r in rc) <= 1e-6 * mean


def test_risk_parity_unchanged_without_history_or_with_zero_variance():
    overlay = RiskParity(lookback_days=4)
    w = {"A": 0.3, "B": 0.3}
    short = {"A": alternating(0.01), "B": alternating(0.02)}
    assert overlay.apply(dict(w), ctx_for(short, index=3)) == w
    flat = {"A": alternating(0.01), "B": [100.0] * 5}
    assert overlay.apply(dict(w), ctx_for(flat)) == w
    assert overlay.apply({"A": 0.0, "B": 0.0}, ctx_for(flat)) == {"A": 0.0, "B": 0.0}
    assert overlay.applied == 0


def test_risk_parity_ignores_zero_weight_asset_even_if_flat():
    closes = {"A": alternating(0.01), "B": alternating(0.03), "C": [100.0] * 5}
    out = RiskParity(lookback_days=4).apply({"A": 0.5, "B": 0.5, "C": 0.0}, ctx_for(closes))
    assert out == {"A": pytest.approx(0.75), "B": pytest.approx(0.25), "C": 0.0}


def test_risk_parity_validation_and_reset():
    for bad in (0, -1, math.nan, math.inf):
        with pytest.raises(ValueError):
            RiskParity(bad)
    overlay = RiskParity(lookback_days=4)
    overlay.apply({"A": 0.5, "B": 0.5}, ctx_for({"A": alternating(0.01), "B": alternating(0.03)}))
    overlay.reset()
    assert overlay.applied == 0


# --- DrawdownBreaker -------------------------------------------------------


def breaker_ctx(equity, time, symbols=("A", "B")):
    market = SimpleNamespace(time=time, symbols=symbols)
    return Context(market, PortfolioView(equity, {}, (), equity), 24.0, 0)


def run_breaker(breaker, equities, step=DAY_MS):
    """force() on a series of equities, one per `step`; returns what it said each time."""
    return [breaker.force(breaker_ctx(e, i * step)) for i, e in enumerate(equities)]


CASH = {"A": 0.0, "B": 0.0}


def test_breaker_trips_at_exactly_the_threshold():
    assert run_breaker(DrawdownBreaker(0.25, 1), [100, 120, 90.0 + 1e-9]) == [None, None, None]
    assert run_breaker(DrawdownBreaker(0.25, 1), [100, 120, 90.0]) == [None, None, CASH]


def test_breaker_holds_cash_for_the_cooldown_then_reengages_with_a_new_peak():
    breaker = DrawdownBreaker(0.2, cooldown_days=3)
    #            day: 0    1    2   3   4   5   6   7   8   9
    out = run_breaker(breaker, [100, 110, 88, 50, 120, 60, 70, 60, 57, 55.9])
    # Trips on day 2 (88 = 0.8 * 110), cash through day 4, re-engages on day 5 with
    # peak 60, so day 8 (57) is fine and day 9 (55.9 < 0.8 * 70) trips again.
    assert out == [None, None, CASH, CASH, CASH, None, None, None, None, CASH]
    assert breaker.summary() == {
        "max_drawdown": 0.2, "cooldown_days": 3, "trips": 2, "trip_times": [2 * DAY_MS, 9 * DAY_MS],
    }


def test_breaker_cooldown_is_measured_in_bar_time():
    breaker = DrawdownBreaker(0.1, cooldown_days=0.5)
    out = run_breaker(breaker, [100, 80, 80, 80, 80], step=DAY_MS // 4)
    assert out == [None, CASH, CASH, None, None]  # 6h and 12h after the trip: cash, then re-engage


def test_breaker_zero_cooldown_reengages_on_the_next_bar_without_retripping():
    breaker = DrawdownBreaker(0.1, cooldown_days=0)
    assert run_breaker(breaker, [100, 80, 79, 78]) == [None, CASH, None, None]


def test_breaker_apply_is_a_no_op_and_reset_clears_state():
    breaker = DrawdownBreaker(0.1, 1)
    run_breaker(breaker, [100, 50])
    w = {"A": 0.5}
    assert breaker.apply(w, breaker_ctx(50, 0)) is w
    breaker.reset()
    assert breaker.summary()["trips"] == 0
    assert run_breaker(breaker, [50, 50]) == [None, None]  # old peak and cooldown forgotten


@pytest.mark.parametrize("kwargs", [
    {"max_drawdown": 0}, {"max_drawdown": 1}, {"max_drawdown": -0.1}, {"max_drawdown": math.nan},
    {"cooldown_days": -1}, {"cooldown_days": math.nan}, {"cooldown_days": math.inf},
])
def test_breaker_validation(kwargs):
    with pytest.raises(ValueError):
        DrawdownBreaker(**kwargs)


# --- build_overlays ----------------------------------------------------------


def test_build_overlays_order_and_arguments():
    overlays = build_overlays(
        target_vol=0.4, vol_lookback_days=10, risk_parity=True, risk_lookback_days=20,
        max_weight=0.5, max_drawdown=0.3, cooldown_days=2,
    )
    assert [type(o) for o in overlays] == [DrawdownBreaker, RiskParity, VolTarget, PositionCap]
    breaker, parity, vol, cap = overlays
    assert (breaker.max_drawdown, breaker.cooldown_days) == (0.3, 2)
    assert parity.lookback_days == 20
    assert (vol.target_vol, vol.lookback_days) == (0.4, 10)
    assert cap.max_weight == 0.5
    assert build_overlays() == []
    assert [type(o) for o in build_overlays(max_weight=0.5, max_drawdown=0.2)] == [DrawdownBreaker, PositionCap]


# --- End to end --------------------------------------------------------------


class EqualWeight(WeightStrategy):
    def target_weights(self, ctx):
        return {s: 1 / len(ctx.market.symbols) for s in ctx.market.symbols}


def path_candles(paths, start=1_704_067_200_000):
    """Hourly candles from close paths: each bar opens at the previous close."""
    out = {}
    for symbol, closes in paths.items():
        bars = []
        for i, close in enumerate(closes):
            open_ = closes[i - 1] if i else close
            bars.append(Candle(symbol, start + i * HOUR_MS, open_, max(open_, close), min(open_, close), close, 1.0))
        out[symbol] = bars
    return out


def run_twice(candles, agent):
    first = run_backtest(candles, [agent], bars_per_year=BPY)
    second = run_backtest(candles, [agent], bars_per_year=BPY)
    a, b = first.agents[0], second.agents[0]
    assert json.dumps(first.to_dict(), sort_keys=True) == json.dumps(second.to_dict(), sort_keys=True)
    assert a.errors == [] and a.rejections == []
    return a


def test_end_to_end_gbm_with_every_overlay():
    candles = generate_gbm(["AAA", "BBB", "CCC"], 24 * 60, "1h", seed=3, annual_vol=0.9)
    agent = EqualWeight(
        rebalance_every=24, target_vol=0.4, vol_lookback_days=10, risk_parity=True, risk_lookback_days=10,
        max_weight=0.3, max_drawdown=0.25, cooldown_days=3,
    )
    result = run_twice(candles, agent)
    assert result.fills
    summaries = {o["type"]: o for o in result.extra["overlays"]}
    assert summaries["RiskParity"]["applied"] > 0
    assert summaries["VolTarget"]["last_vol"] > 0
    assert summaries["VolTarget"]["scaled_down"] > 0
    json.dumps(result.extra, allow_nan=False)
    # The cap is applied last, so the final targets respect it.
    assert all(w <= 0.3 + 1e-12 for w in agent.last_targets.values())


def test_end_to_end_crash_trips_breaker_goes_to_cash_and_waits_out_the_cooldown():
    flat, crash, after = [100.0] * 30, [100.0 * 0.95**k for k in range(1, 9)], [100.0 * 0.95**8] * 120
    candles = path_candles({"AAA": flat + crash + after, "BBB": flat + crash + after})
    agent = EqualWeight(rebalance_every=1, max_drawdown=0.2, cooldown_days=2)
    result = run_twice(candles, agent)

    breaker = result.extra["overlays"][0]
    assert breaker["type"] == "DrawdownBreaker" and breaker["trips"] == 1
    trip = breaker["trip_times"][0]
    times = [t for t, _ in result.equity_curve]
    assert times[30] < trip <= times[37]

    # Both holdings are sold at the next bar's open...
    sells = [f for f in result.fills if f.kind is FillKind.SPOT_SELL]
    assert {f.symbol for f in sells} == {"AAA", "BBB"}
    assert {f.time for f in sells} == {trip + HOUR_MS}
    # ...then the account is all cash (flat equity) and nothing trades during the cooldown.
    end = trip + 2 * DAY_MS
    assert not [f for f in result.fills if trip + HOUR_MS < f.time <= end]
    cash_equity = {e for t, e in result.equity_curve if trip + HOUR_MS <= t <= end}
    assert len(cash_equity) == 1
    # After the cooldown it re-engages (buys again at the following open) and does not re-trip.
    rebuys = [f for f in result.fills if f.time > end]
    assert {f.kind for f in rebuys} == {FillKind.SPOT_BUY}
    assert min(f.time for f in rebuys) == end + HOUR_MS


def test_end_to_end_vol_target_and_risk_parity_on_hand_built_paths():
    # A swings 3% a bar (very high vol), B about 0.1%: risk parity gives the calm asset
    # most of the weight, then the vol target scales the whole book down.
    n = 24 * 12
    a = closes_from_returns([0.03 if i % 2 else -0.03 for i in range(n - 1)])
    b = closes_from_returns([0.001 if i % 3 else -0.002 for i in range(n - 1)])
    agent = EqualWeight(rebalance_every=24, target_vol=0.1, vol_lookback_days=5, risk_parity=True, risk_lookback_days=5)
    result = run_twice(path_candles({"AAA": a, "BBB": b}), agent)
    targets = agent.last_targets
    assert targets["BBB"] > 10 * targets["AAA"] > 0
    vol = result.extra["overlays"][1]
    assert vol["type"] == "VolTarget" and vol["scaled_down"] > 0
    assert vol["last_scale"] == pytest.approx(0.1 / vol["last_vol"])
    assert sum(targets.values()) == pytest.approx(vol["last_scale"])  # risk parity kept the total at 1
    assert result.fills
