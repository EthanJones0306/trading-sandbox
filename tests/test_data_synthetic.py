import math

import pytest

from sandbox.data.synthetic import generate_gbm

HOUR = 3_600_000
DEFAULT_START = 1_704_067_200_000


def test_same_arguments_give_identical_output():
    a = generate_gbm(["BTC", "ETH"], 200, seed=7)
    b = generate_gbm(["BTC", "ETH"], 200, seed=7)
    assert a == b


def test_different_seeds_and_symbols_differ():
    a = generate_gbm(["BTC", "ETH"], 50, seed=1)
    b = generate_gbm(["BTC", "ETH"], 50, seed=2)
    assert a["BTC"] != b["BTC"]
    assert [c.close for c in a["BTC"]] != [c.close for c in a["ETH"]]


def test_symbol_stream_depends_only_on_seed_and_index():
    a = generate_gbm(["BTC", "ETH"], 50, seed=3)
    b = generate_gbm(["BTC", "SOL"], 50, seed=3)
    assert a["BTC"] == b["BTC"]


@pytest.mark.parametrize("seed", range(20))
@pytest.mark.parametrize("interval", ["1m", "1h", "1d"])
def test_ohlc_invariants(seed, interval):
    data = generate_gbm(["A", "B", "C"], 500, interval=interval, seed=seed, annual_vol=1.5)
    for candles in data.values():
        assert candles[0].open == 100.0
        for prev, bar in zip(candles, candles[1:]):
            assert bar.open == prev.close
        for bar in candles:
            assert 0 < bar.low <= min(bar.open, bar.close)
            assert max(bar.open, bar.close) <= bar.high
            assert bar.volume > 0
            assert all(math.isfinite(v) for v in (bar.open, bar.high, bar.low, bar.close, bar.volume))


def test_all_symbols_share_timestamps():
    data = generate_gbm(["A", "B", "C"], 100, interval="4h", start_ms=0)
    expected = [i * 4 * HOUR for i in range(100)]
    for symbol, candles in data.items():
        assert [c.open_time for c in candles] == expected
        assert all(c.symbol == symbol for c in candles)


def test_defaults_and_key_order():
    data = generate_gbm(["ZED", "ALPHA"], 3)
    assert list(data) == ["ZED", "ALPHA"]
    assert data["ZED"][0].open_time == DEFAULT_START
    assert data["ZED"][1].open_time == DEFAULT_START + HOUR


def test_start_price_mapping():
    data = generate_gbm(["BTC", "ETH"], 5, start_price={"BTC": 40_000.0, "ETH": 2_000.0})
    assert data["BTC"][0].open == 40_000.0
    assert data["ETH"][0].open == 2_000.0


def test_zero_bars_and_zero_vol():
    assert generate_gbm(["A"], 0) == {"A": []}
    flat = generate_gbm(["A"], 10, annual_vol=0.0)["A"]
    assert all(c.open == c.high == c.low == c.close == 100.0 for c in flat)


def test_drift_scales_per_bar():
    candles = generate_gbm(["A"], 365, interval="1d", annual_drift=0.1, annual_vol=0.0)["A"]
    assert candles[-1].close == pytest.approx(100.0 * math.exp(0.1))


@pytest.mark.parametrize(
    "kwargs",
    [
        {"n_bars": -1},
        {"annual_vol": -0.1},
        {"start_price": 0.0},
        {"start_price": {"OTHER": 1.0}},
        {"interval": "2h"},
    ],
)
def test_invalid_arguments(kwargs):
    args = {"symbols": ["A"], "n_bars": 5, **kwargs}
    with pytest.raises(ValueError):
        generate_gbm(**args)


def test_duplicate_symbols_rejected():
    with pytest.raises(ValueError, match="unique"):
        generate_gbm(["A", "A"], 5)
