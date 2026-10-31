import json
import math

import pytest

from sandbox.metrics import (
    Metrics,
    benchmark_curve,
    compute_metrics,
    drawdown_series,
    max_drawdown,
    round_trip_net_pnl,
)
from sandbox.types import Fill, FillKind


def curve(*values):
    return [(i * 1000, float(v)) for i, v in enumerate(values)]


def fill(kind, fee=0.0, pnl=0.0):
    return Fill(time=0, kind=kind, symbol="A", quantity=1.0, price=1.0, fee=fee, realized_pnl=pnl)


# --- drawdowns -------------------------------------------------------------------

def test_known_drawdown():
    assert drawdown_series([100, 120, 60, 90]) == pytest.approx([0.0, 0.0, 0.5, 0.25])
    assert max_drawdown([100, 120, 60, 90]) == pytest.approx(0.5)


def test_drawdown_edge_cases():
    assert max_drawdown([]) == 0.0
    assert max_drawdown([100, 110, 120]) == 0.0
    assert max_drawdown([100, 0]) == 1.0
    with pytest.raises(ValueError):
        drawdown_series([0, 10])


# --- compute_metrics -------------------------------------------------------------

def test_flat_curve():
    m = compute_metrics(curve(100, 100, 100), [], bars_per_year=2)
    assert m.total_return == 0.0
    assert m.cagr == 0.0
    assert m.volatility == 0.0
    assert m.sharpe is None and m.sortino is None
    assert m.max_drawdown == 0.0 and m.calmar is None
    assert m.final_equity == 100.0


def test_steady_growth_over_exactly_one_year():
    m = compute_metrics(curve(100, 110, 121), [], bars_per_year=2)
    assert m.total_return == pytest.approx(0.21)
    assert m.cagr == pytest.approx(0.21)
    assert m.volatility == pytest.approx(0.0, abs=1e-12)
    assert m.sharpe is None  # identical returns: zero stdev up to float noise
    assert m.sortino is None  # no downside
    assert m.max_drawdown == 0.0 and m.calmar is None


def test_cagr_for_one_and_two_years():
    assert compute_metrics(curve(100, 110, 120, 130, 150), [], 4).cagr == pytest.approx(0.5)
    assert compute_metrics(curve(100, 105, 120, 130, 144), [], 2).cagr == pytest.approx(0.2)


def test_single_point_has_no_rates():
    m = compute_metrics(curve(100), [], bars_per_year=365)
    assert m.total_return == 0.0
    assert m.cagr is None and m.volatility is None and m.sharpe is None and m.sortino is None


def test_sharpe_none_with_fewer_than_two_returns():
    m = compute_metrics(curve(100, 120), [], bars_per_year=365)
    assert m.volatility is None and m.sharpe is None and m.sortino is None
    assert m.total_return == pytest.approx(0.2)


def test_hand_computed_risk_ratios():
    # returns +10%, -5%: mean 0.025, sample stdev 0.075*sqrt(2), downside dev sqrt(0.05^2 / 2)
    m = compute_metrics(curve(100, 110, 104.5), [], bars_per_year=4)
    assert m.volatility == pytest.approx(0.075 * math.sqrt(2) * 2)
    assert m.sharpe == pytest.approx(math.sqrt(2) / 3)
    assert m.sortino == pytest.approx(math.sqrt(2))


def test_sortino_none_without_downside_but_sharpe_defined():
    m = compute_metrics(curve(100, 110, 132), [], bars_per_year=4)
    assert m.sharpe is not None
    assert m.sortino is None


def test_drawdown_and_calmar():
    m = compute_metrics(curve(100, 120, 60, 90), [], bars_per_year=3)
    assert m.max_drawdown == pytest.approx(0.5)
    assert m.cagr == pytest.approx(-0.1)
    assert m.calmar == pytest.approx(-0.2)


def test_wiped_out_account():
    m = compute_metrics(curve(100, 50, 0), [], bars_per_year=2)
    assert m.cagr == -1.0
    assert m.max_drawdown == 1.0
    assert m.calmar == -1.0
    assert m.total_return == -1.0


def test_trade_stats_and_win_rate_net_of_entry_and_exit_fees():
    def f(kind, qty=1.0, fee=0.0, pnl=0.0, sym="X", pid=None):
        return Fill(0, kind, sym, qty, 100.0, fee, realized_pnl=pnl, position_id=pid)

    fills = [
        f(FillKind.SPOT_BUY, qty=10, fee=2.0),
        f(FillKind.SPOT_SELL, qty=5, fee=1.0, pnl=3.0),  # 3 - 1 - 1 (half the entry fee) = +1: win
        f(FillKind.SPOT_SELL, qty=5, fee=1.0, pnl=1.5),  # 1.5 - 1 - 1 = -0.5: loss despite gross gain
        f(FillKind.OPEN_LONG, fee=4.0, pid=1),
        f(FillKind.CLOSE_LONG, fee=1.0, pnl=5.0, pid=1),  # 5 - 1 - 4 = 0: break-even is not a win
        f(FillKind.OPEN_SHORT, fee=1.0, pid=2),
        f(FillKind.LIQUIDATION, pnl=-50.0, pid=2),
    ]
    assert round_trip_net_pnl(fills) == pytest.approx([1.0, -0.5, 0.0, -51.0])
    m = compute_metrics(curve(100, 100), fills, bars_per_year=365)
    assert m.n_trades == 7
    assert m.n_round_trips == 4
    assert m.win_rate == pytest.approx(0.25)
    assert m.total_fees == pytest.approx(10.0)


def test_reviewer_case_gross_win_is_net_loss():
    # buy 10 @ 100, sell @ 100.15, 10bps fees: gross +1.5, fees ~2.0 -> a loss
    buy = Fill(0, FillKind.SPOT_BUY, "X", 10, 100.0, 1.0)
    sell = Fill(1, FillKind.SPOT_SELL, "X", 10, 100.15, 1.0015, realized_pnl=1.5)
    assert compute_metrics(curve(100, 100), [buy, sell], bars_per_year=365).win_rate == 0.0


def test_win_rate_none_without_round_trips():
    m = compute_metrics(curve(100, 100), [fill(FillKind.SPOT_BUY, fee=1.0)], bars_per_year=365)
    assert m.n_round_trips == 0 and m.win_rate is None


def test_exposure():
    assert compute_metrics(curve(1, 1, 1, 1), [], 365, [True, False, True, True]).exposure == 0.75
    assert compute_metrics(curve(1, 1), [], 365).exposure is None


@pytest.mark.parametrize(
    "equity_curve, bars_per_year, in_market",
    [
        ([], 365, None),  # empty
        (curve(0, 100), 365, None),  # non-positive start
        (curve(-5, 100), 365, None),
        (curve(100, 110), 0, None),  # bad annualization
        ([(0, 100.0), (0, 110.0)], 365, None),  # times not increasing
        (curve(100, 110), 365, [True]),  # in_market length mismatch
    ],
)
def test_invalid_inputs(equity_curve, bars_per_year, in_market):
    with pytest.raises(ValueError):
        compute_metrics(equity_curve, [], bars_per_year, in_market)


def test_to_dict_is_json_friendly_even_when_cagr_overflows():
    m = compute_metrics(curve(100, 1e300), [], bars_per_year=1e6)
    assert m.cagr == math.inf
    d = m.to_dict()
    assert d["cagr"] is None and d["calmar"] is None
    assert set(d) == set(Metrics.__dataclass_fields__)
    json.dumps(d, allow_nan=False)


# --- benchmark_curve -------------------------------------------------------------

def test_benchmark_curve_equal_weight():
    closes = {"A": [10.0, 20.0, 15.0], "B": [100.0, 100.0, 50.0]}
    assert benchmark_curve(closes, [0, 1, 2], 1000.0) == [
        (0, pytest.approx(1000.0)),
        (1, pytest.approx(1500.0)),
        (2, pytest.approx(1000.0)),
    ]


@pytest.mark.parametrize(
    "closes, times, equity",
    [
        ({"A": [1.0, 2.0], "B": [1.0]}, [0, 1], 100.0),  # unequal lengths
        ({"A": [1.0, 2.0]}, [0], 100.0),  # closes vs times mismatch
        ({}, [0], 100.0),  # no symbols
        ({"A": []}, [], 100.0),  # no bars
        ({"A": [0.0, 1.0]}, [0, 1], 100.0),  # first close not positive
        ({"A": [1.0, 2.0]}, [0, 1], 0.0),  # bad starting equity
    ],
)
def test_benchmark_curve_validation(closes, times, equity):
    with pytest.raises(ValueError):
        benchmark_curve(closes, times, equity)
