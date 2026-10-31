"""download() and load_aligned() from sandbox.data; no network access."""
import pytest

import sandbox.data as data
from sandbox.data import CandleStore, download, load_aligned
from sandbox.types import Candle

HOUR = 3_600_000
T0 = 1_704_067_200_000


def bars(symbol, offsets):
    return [Candle(symbol, T0 + k * HOUR, 1.0, 2.0, 0.5, 1.5, 3.0) for k in offsets]


@pytest.fixture
def store():
    with CandleStore(":memory:") as s:
        yield s


def test_public_api_is_exported():
    for name in data.__all__:
        assert hasattr(data, name)


def test_load_aligned_keeps_only_common_timestamps(store):
    store.upsert("1h", bars("BTCUSDT", [0, 1, 2, 3, 4]))
    store.upsert("1h", bars("ETHUSDT", [1, 2, 4, 5]))
    store.upsert("1h", bars("SOLUSDT", [0, 1, 2, 4]))
    aligned = load_aligned(store, ["SOLUSDT", "BTCUSDT", "ETHUSDT"], "1h")
    assert list(aligned) == ["SOLUSDT", "BTCUSDT", "ETHUSDT"]
    expected = [T0 + k * HOUR for k in (1, 2, 4)]
    for symbol, candles in aligned.items():
        assert [c.open_time for c in candles] == expected
        assert all(c.symbol == symbol for c in candles)


def test_load_aligned_respects_range(store):
    store.upsert("1h", bars("BTCUSDT", range(10)))
    store.upsert("1h", bars("ETHUSDT", range(10)))
    aligned = load_aligned(store, ["BTCUSDT", "ETHUSDT"], "1h", T0 + 3 * HOUR, T0 + 6 * HOUR)
    assert [c.open_time for c in aligned["ETHUSDT"]] == [T0 + k * HOUR for k in (3, 4, 5)]


def test_load_aligned_names_missing_symbols(store):
    store.upsert("1h", bars("BTCUSDT", [0, 1]))
    store.upsert("1h", bars("ETHUSDT", [5]))
    with pytest.raises(ValueError) as excinfo:
        load_aligned(store, ["BTCUSDT", "ETHUSDT", "DOGEUSDT"], "1h", end_ms=T0 + 2 * HOUR)
    message = str(excinfo.value)
    assert "ETHUSDT" in message and "DOGEUSDT" in message
    assert "BTCUSDT" not in message


def test_load_aligned_requires_symbols(store):
    with pytest.raises(ValueError):
        load_aligned(store, [], "1h")


def test_download_fetches_and_stores_each_symbol(store, monkeypatch):
    calls = []

    def fake_fetch(symbol, interval, start_ms, end_ms, session=None):
        calls.append((symbol, interval, start_ms, end_ms, session))
        n = {"BTCUSDT": 3, "ETHUSDT": 2}[symbol]
        return bars(symbol, range(n))

    monkeypatch.setattr(data, "fetch_klines", fake_fetch)
    session = object()
    lines = []
    written = download(store, ["btcusdt", "EthUsdt"], "1h", T0, T0 + 3 * HOUR,
                       session=session, log=lines.append)

    assert written == {"BTCUSDT": 3, "ETHUSDT": 2}
    assert calls == [("BTCUSDT", "1h", T0, T0 + 3 * HOUR, session),
                     ("ETHUSDT", "1h", T0, T0 + 3 * HOUR, session)]
    assert len(store.load("BTCUSDT", "1h")) == 3
    assert len(lines) == 2 and "BTCUSDT" in lines[0] and "ETHUSDT" in lines[1]
