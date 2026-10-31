import sqlite3

import pytest

from sandbox.data.store import CandleStore
from sandbox.types import Candle

HOUR = 3_600_000
T0 = 1_704_067_200_000


def bars(symbol, n, start=T0, close=100.0):
    return [Candle(symbol, start + i * HOUR, 100.0, 101.0, 99.0, close + i, 10.0 + i) for i in range(n)]


@pytest.fixture
def store():
    with CandleStore(":memory:") as s:
        yield s


def test_round_trip_in_memory(store):
    candles = bars("BTCUSDT", 5)
    assert store.upsert("1h", candles) == 5
    assert store.load("BTCUSDT", "1h") == candles


def test_load_is_sorted_and_scoped_by_symbol_and_interval(store):
    candles = bars("BTCUSDT", 4)
    store.upsert("1h", reversed(candles))
    store.upsert("1h", bars("ETHUSDT", 2))
    store.upsert("4h", bars("BTCUSDT", 3, close=500.0))
    assert store.load("BTCUSDT", "1h") == candles
    assert len(store.load("BTCUSDT", "4h")) == 3
    assert store.load("SOLUSDT", "1h") == []


def test_upsert_overwrites_existing_rows(store):
    store.upsert("1h", bars("BTCUSDT", 3))
    replacement = Candle("BTCUSDT", T0 + HOUR, 1.0, 2.0, 0.5, 1.5, 99.0)
    assert store.upsert("1h", [replacement]) == 1
    loaded = store.load("BTCUSDT", "1h")
    assert len(loaded) == 3
    assert loaded[1] == replacement


def test_upsert_accepts_generators_and_empty_input(store):
    assert store.upsert("1h", (c for c in bars("BTCUSDT", 2))) == 2
    assert store.upsert("1h", []) == 0


def test_load_range_is_half_open(store):
    store.upsert("1h", bars("BTCUSDT", 10))
    loaded = store.load("BTCUSDT", "1h", T0 + 2 * HOUR, T0 + 5 * HOUR)
    assert [c.open_time for c in loaded] == [T0 + 2 * HOUR, T0 + 3 * HOUR, T0 + 4 * HOUR]
    assert len(store.load("BTCUSDT", "1h", start_ms=T0 + 8 * HOUR)) == 2
    assert len(store.load("BTCUSDT", "1h", end_ms=T0 + HOUR)) == 1
    assert store.load("BTCUSDT", "1h", T0 + 3 * HOUR, T0 + 3 * HOUR) == []


def test_coverage(store):
    assert store.coverage("BTCUSDT", "1h") is None
    store.upsert("1h", bars("BTCUSDT", 6))
    assert store.coverage("BTCUSDT", "1h") == (T0, T0 + 5 * HOUR, 6)
    assert store.coverage("BTCUSDT", "4h") is None


def test_symbols(store):
    assert store.symbols("1h") == []
    store.upsert("1h", bars("ETHUSDT", 1) + bars("BTCUSDT", 1))
    store.upsert("4h", bars("SOLUSDT", 1))
    assert store.symbols("1h") == ["BTCUSDT", "ETHUSDT"]
    assert store.symbols("4h") == ["SOLUSDT"]


def test_rejects_unknown_interval(store):
    with pytest.raises(ValueError, match="Unknown interval"):
        store.upsert("2h", bars("BTCUSDT", 1))
    with pytest.raises(ValueError):
        store.load("BTCUSDT", "2h")
    with pytest.raises(ValueError):
        store.coverage("BTCUSDT", "2h")
    with pytest.raises(ValueError):
        store.symbols("2h")


def test_persists_to_file_and_creates_parent_dirs(tmp_path):
    path = tmp_path / "nested" / "dir" / "candles.sqlite"
    candles = bars("BTCUSDT", 3)
    with CandleStore(path) as store:
        store.upsert("1h", candles)
    assert path.exists()
    with CandleStore(str(path)) as store:
        assert store.load("BTCUSDT", "1h") == candles


def test_schema(store):
    columns = [row[1] for row in store._conn.execute("PRAGMA table_info(candles)")]
    assert columns == ["symbol", "interval", "open_time", "open", "high", "low", "close", "volume"]


def test_close_and_context_manager():
    store = CandleStore(":memory:")
    store.close()
    with pytest.raises(sqlite3.ProgrammingError):
        store.load("BTCUSDT", "1h")
    with CandleStore(":memory:") as managed:
        pass
    with pytest.raises(sqlite3.ProgrammingError):
        managed.load("BTCUSDT", "1h")
