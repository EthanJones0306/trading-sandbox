import math

import pytest

from sandbox.agents.indicators import (
    bollinger,
    check_window,
    daily_closes,
    daily_volatility,
    ema_series,
    macd,
    recent_daily_closes,
    rsi,
    sma,
    total_return,
)
from sandbox.types import Candle
from tests.agent_fakes import FakeMarket


def bars(closes):
    return [Candle("AAA", i, c, c, c, c, 1.0) for i, c in enumerate(closes)]


# --- daily_closes --------------------------------------------------------------

def test_daily_closes_steps_back_from_the_latest_bar():
    history = bars(range(10))
    assert daily_closes(history, 3, 10) == [0, 3, 6, 9]
    assert daily_closes(history, 3, 2) == [6, 9]
    assert daily_closes(history, 2.6, 2) == [6, 9]  # step is round(bars_per_day)
    assert daily_closes(history, 0.5, 3) == [7, 8, 9]  # at least one bar per step
    assert daily_closes([], 24, 5) == []


def test_recent_daily_closes_fetches_only_the_bars_needed():
    market = FakeMarket({"AAA": [float(i) for i in range(100)]}, index=99)
    assert recent_daily_closes(market, "AAA", 24, 3) == [51.0, 75.0, 99.0]
    assert market.lookbacks == [49]
    market = FakeMarket({"AAA": [1.0, 2.0]}, index=1)
    assert recent_daily_closes(market, "AAA", 24, 3) == [2.0]  # not enough history: fewer values


# --- moving averages -----------------------------------------------------------

def test_sma():
    assert sma([1, 2, 3, 4, 5], 3) == pytest.approx(4.0)
    assert sma([1, 2, 3], 3) == pytest.approx(2.0)
    assert sma([1, 2], 3) is None


def test_ema_series_seeded_with_first_value():
    assert ema_series([1, 2, 3], 3) == pytest.approx([1.0, 1.5, 2.25])  # alpha = 0.5
    assert ema_series([10, 20, 5], 1) == pytest.approx([10.0, 20.0, 5.0])  # alpha = 1
    assert ema_series([1, 2], 3) is None


# --- RSI -----------------------------------------------------------------------

# StockCharts' RSI worked example (14 periods): closes and published RSI values.
TEXTBOOK_CLOSES = [
    44.3389, 44.0902, 44.1497, 43.6124, 44.3278, 44.8264, 45.0955, 45.4245, 45.8433, 46.0826,
    45.8931, 46.0328, 45.6140, 46.2820, 46.2820, 46.0028, 46.0328, 46.4116, 46.2222, 45.6439,
    46.2122, 46.2521, 45.7137, 46.4515, 45.7835, 45.3548, 44.0288, 44.1783, 44.2181, 44.5672,
    43.4205, 42.6628, 43.1314,
]
TEXTBOOK_RSI = [
    70.53, 66.32, 66.55, 69.41, 66.36, 57.97, 62.93, 63.26, 56.06, 62.38,
    54.71, 50.42, 39.99, 41.46, 41.87, 45.46, 37.30, 33.08, 37.77,
]


def test_rsi_matches_textbook_example():
    got = [rsi(TEXTBOOK_CLOSES[:k], 14) for k in range(15, len(TEXTBOOK_CLOSES) + 1)]
    assert got == pytest.approx(TEXTBOOK_RSI, abs=0.005)


def test_rsi_wilder_smoothing_by_hand():
    # changes +1, -1, +2: seed gain = loss = 0.5; then gain = (0.5 + 2) / 2, loss = 0.5 / 2 -> RS = 5
    assert rsi([1, 2, 1, 3], 2) == pytest.approx(100 - 100 / 6)


def test_rsi_edge_cases():
    assert rsi([1, 2, 3], 2) == 100.0  # no losses
    assert rsi([3, 2, 1], 2) == 0.0
    assert rsi([5, 5, 5], 2) == 50.0  # flat
    assert rsi([1, 2], 2) is None  # needs n + 1 values


# --- Bollinger -------------------------------------------------------------------

def test_bollinger_uses_population_stdev_of_the_last_n():
    values = [100, 2, 4, 4, 4, 5, 5, 7, 9]  # last 8: mean 5, population stdev 2
    assert bollinger(values, 8, 2.0) == pytest.approx((1.0, 5.0, 9.0))
    assert bollinger(values, 8, 1.5) == pytest.approx((2.0, 5.0, 8.0))
    assert bollinger(values[:7], 8) is None


# --- MACD --------------------------------------------------------------------------

def test_macd_by_hand():
    # fast=1 EMA is the series itself; slow=2 EMA (alpha 2/3): 3, 5, 23/3, 95/9
    # MACD line: 0, 1, 4/3, 13/9; signal=2 EMA of it: 0, 2/3, 10/9, 4/3
    assert macd([3, 6, 9, 12], 1, 2, 2) == pytest.approx((13 / 9, 4 / 3))
    assert macd([12, 9, 6, 3], 1, 2, 2) == pytest.approx((-13 / 9, -4 / 3))


def test_macd_needs_slow_plus_signal_values():
    assert macd([3, 6, 9], 1, 2, 2) is None
    assert macd(list(range(1, 35)), 12, 26, 9) is None
    assert macd(list(range(1, 36)), 12, 26, 9) is not None


def test_macd_rejects_fast_not_below_slow():
    with pytest.raises(ValueError):
        macd([1.0] * 50, 26, 12, 9)


# --- returns and volatility ----------------------------------------------------------

def test_total_return():
    assert total_return([100, 110, 121], 2) == pytest.approx(0.21)
    assert total_return([100, 110, 121], 1) == pytest.approx(0.1)
    assert total_return([100, 110, 121], 3) is None


def test_daily_volatility_is_sample_stdev_of_log_returns():
    values = [math.exp(x) for x in (0, 1, 3, 2)]  # log returns 1, 2, -1
    assert daily_volatility(values, 3) == pytest.approx(math.sqrt(7 / 3))
    assert daily_volatility(values, 2) == pytest.approx(math.sqrt(4.5))  # last two: 2, -1
    assert daily_volatility(values, 4) is None
    assert daily_volatility([5, 5, 5], 2) == 0.0


# --- validation ----------------------------------------------------------------------

@pytest.mark.parametrize(
    "call",
    [
        lambda: sma([1, 2], 0),
        lambda: sma([1, 2], 1.0),
        lambda: ema_series([1, 2], True),
        lambda: rsi([1, 2, 3], 0),
        lambda: bollinger([1, 2, 3], -1),
        lambda: total_return([1, 2], 0),
        lambda: daily_volatility([1, 2, 3], 1),  # sample stdev needs two returns
        lambda: macd([1.0] * 50, 0, 26, 9),
    ],
)
def test_bad_windows_raise(call):
    with pytest.raises(ValueError):
        call()


def test_check_window_message_names_the_parameter():
    with pytest.raises(ValueError, match="top_k must be an integer >= 1"):
        check_window(0, label="top_k")
