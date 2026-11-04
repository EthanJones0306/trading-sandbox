"""fetch_daily and download(source="tiingo") against a fake HTTP session; no network access."""
import pytest
import requests

import sandbox.data as data
from sandbox.data import CandleStore, TiingoError, download, fetch_daily
from sandbox.data.tiingo import TIINGO_URL
from sandbox.types import Candle

DAY = 86_400_000
T0 = 1_761_436_800_000  # 2025-10-26 00:00 UTC
FAKE_KEY = "fake-tiingo-key-0123456789abcdef"
NOW = T0 + 30 * DAY + 15 * 3_600_000  # 2025-11-25 15:00 UTC


def iso(ms):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT00:00:00.000Z")


def row(day_ms, close=101.0, **overrides):
    """A Tiingo daily row whose raw prices differ from its adjusted prices."""
    r = {
        "date": iso(day_ms),
        "open": 200.0, "high": 220.0, "low": 190.0, "close": 2 * close, "volume": 1000,
        "adjOpen": 100.0, "adjHigh": 110.0, "adjLow": 95.0, "adjClose": close, "adjVolume": 2000,
        "divCash": 0.0, "splitFactor": 1.0,
    }
    r.update(overrides)
    return r


class FakeResponse:
    def __init__(self, status_code=200, payload=None, headers=None, text=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.text = text if text is not None else ("" if payload is None else repr(payload))

    def json(self):
        if self._payload is None:
            raise ValueError("no JSON")
        return self._payload


class ScriptedSession:
    """Returns pre-scripted responses (or raises exceptions) in order, recording each call."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []
        self.closed = False

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": dict(params), "headers": dict(headers),
                           "timeout": timeout})
        response = self._responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class SleepRecorder:
    def __init__(self):
        self.delays = []

    def __call__(self, seconds):
        self.delays.append(seconds)


def no_sleep(_seconds):
    raise AssertionError("sleep should not be called")


def fetch(session, start=T0, end=T0 + 10 * DAY, **kwargs):
    kwargs.setdefault("key", FAKE_KEY)
    kwargs.setdefault("now_ms", NOW)
    kwargs.setdefault("sleep", no_sleep)
    return fetch_daily("spy", start, end, session=session, **kwargs)


@pytest.fixture(autouse=True)
def no_real_key(monkeypatch):
    monkeypatch.delenv("TIINGO_API_KEY", raising=False)


# --- request shape ------------------------------------------------------------------------

def test_request_url_params_and_auth_header():
    session = ScriptedSession([FakeResponse(payload=[row(T0)])])
    fetch(session, start=T0, end=T0 + 3 * DAY)

    [call] = session.calls
    assert call["url"] == f"{TIINGO_URL}/tiingo/daily/SPY/prices"
    assert call["params"] == {"startDate": "2025-10-26", "endDate": "2025-10-28", "format": "json"}
    assert call["headers"]["Authorization"] == f"Token {FAKE_KEY}"
    assert FAKE_KEY not in call["url"] and FAKE_KEY not in str(call["params"])
    assert call["timeout"] and call["timeout"] > 0


def test_key_defaults_to_environment_and_is_stripped(monkeypatch):
    monkeypatch.setenv("TIINGO_API_KEY", f"  {FAKE_KEY}\n")
    session = ScriptedSession([FakeResponse(payload=[])])
    fetch_daily("SPY", T0, T0 + DAY, session=session, now_ms=NOW, sleep=no_sleep)
    assert session.calls[0]["headers"]["Authorization"] == f"Token {FAKE_KEY}"


def test_mid_day_bounds_query_covering_dates_and_filter_half_open():
    session = ScriptedSession([FakeResponse(payload=[row(T0 + d * DAY) for d in range(4)])])
    candles = fetch(session, start=T0 + DAY // 2, end=T0 + 3 * DAY + 1)
    assert session.calls[0]["params"]["startDate"] == "2025-10-27"
    assert session.calls[0]["params"]["endDate"] == "2025-10-29"
    assert [c.open_time for c in candles] == [T0 + DAY, T0 + 2 * DAY, T0 + 3 * DAY]


def test_empty_or_future_range_makes_no_request():
    session = ScriptedSession([])
    assert fetch(session, start=T0 + 5 * DAY, end=T0 + 5 * DAY) == []
    today = NOW // DAY * DAY
    assert fetch(session, start=today, end=today + 5 * DAY) == []
    assert session.calls == []


# --- parsing ------------------------------------------------------------------------------

def test_uses_adjusted_prices_and_upper_cased_symbol():
    session = ScriptedSession([FakeResponse(payload=[row(T0, close=102.5)])])
    [candle] = fetch(session)
    assert candle == Candle("SPY", T0, 100.0, 110.0, 95.0, 102.5, 2000.0)


def test_open_time_is_bar_date_at_midnight_utc():
    session = ScriptedSession([FakeResponse(payload=[row(T0 + 2 * DAY)])])
    [candle] = fetch(session)
    assert candle.open_time == T0 + 2 * DAY and candle.open_time % DAY == 0


def test_half_open_range_filters_by_bar_date():
    payload = [row(T0 + d * DAY) for d in range(-1, 6)]  # Tiingo returned extra days either side
    session = ScriptedSession([FakeResponse(payload=payload)])
    candles = fetch(session, start=T0, end=T0 + 4 * DAY)
    assert [c.open_time for c in candles] == [T0 + d * DAY for d in range(4)]


def test_todays_bar_is_dropped_but_yesterdays_kept():
    today = NOW // DAY * DAY
    payload = [row(today - 2 * DAY), row(today - DAY), row(today), row(today + DAY)]
    session = ScriptedSession([FakeResponse(payload=payload)])
    candles = fetch(session, start=today - 2 * DAY, end=today + 2 * DAY)
    assert [c.open_time for c in candles] == [today - 2 * DAY, today - DAY]
    assert session.calls[0]["params"]["endDate"] == iso(today - DAY)[:10]


def test_now_default_is_current_time(monkeypatch):
    import sandbox.data.tiingo as tiingo
    monkeypatch.setattr(tiingo.time, "time", lambda: NOW / 1000)
    today = NOW // DAY * DAY
    session = ScriptedSession([FakeResponse(payload=[row(today - DAY), row(today)])])
    candles = fetch_daily("SPY", today - DAY, today + DAY, key=FAKE_KEY, session=session,
                          sleep=no_sleep)
    assert [c.open_time for c in candles] == [today - DAY]


def test_rows_are_sorted_and_deduplicated_last_wins():
    payload = [row(T0 + 2 * DAY), row(T0, close=100.0), row(T0 + DAY), row(T0, close=104.0)]
    session = ScriptedSession([FakeResponse(payload=payload)])
    candles = fetch(session)
    assert [c.open_time for c in candles] == [T0, T0 + DAY, T0 + 2 * DAY]
    assert candles[0].close == 104.0


@pytest.mark.parametrize("bad", [
    {"adjClose": None},
    {"adjOpen": 0.0},
    {"adjLow": -1.0},
    {"adjHigh": 99.0},            # high below open (100)
    {"adjHigh": 101.0, "adjClose": 105.0},  # high below close
    {"adjLow": 101.0},            # low above open (100)
    {"adjLow": 98.0, "adjClose": 97.0},     # low above close
    {"adjClose": "101.0"},
    {"adjClose": float("nan")},
    {"adjClose": True},
    {"adjVolume": None},
    {"adjVolume": -5},
    {"date": None},
    {"date": "not-a-date"},
])
def test_bad_rows_are_skipped_and_counted(bad):
    payload = [row(T0), row(T0 + DAY, **bad), row(T0 + 2 * DAY)]
    session = ScriptedSession([FakeResponse(payload=payload)])
    lines = []
    candles = fetch(session, log=lines.append)
    assert [c.open_time for c in candles] == [T0, T0 + 2 * DAY]
    assert lines == ["SPY 1d: skipped 1 bad row from Tiingo"]


def test_missing_field_and_non_dict_rows_are_skipped():
    missing = row(T0 + DAY)
    del missing["adjHigh"]
    session = ScriptedSession([FakeResponse(payload=[row(T0), missing, "junk", row(T0 + 2 * DAY)])])
    lines = []
    candles = fetch(session, log=lines.append)
    assert len(candles) == 2 and lines == ["SPY 1d: skipped 2 bad rows from Tiingo"]


def test_zero_volume_and_flat_bar_are_valid():
    flat = row(T0, adjOpen=50.0, adjHigh=50.0, adjLow=50.0, adjClose=50.0, adjVolume=0)
    session = ScriptedSession([FakeResponse(payload=[flat])])
    lines = []
    assert fetch(session, log=lines.append) == [Candle("SPY", T0, 50.0, 50.0, 50.0, 50.0, 0.0)]
    assert lines == []


def test_non_list_payload_is_an_error():
    session = ScriptedSession([FakeResponse(payload={"unexpected": 1})])
    with pytest.raises(TiingoError, match="expected a JSON list"):
        fetch(session)


def test_detail_payload_with_200_is_an_error():
    session = ScriptedSession([FakeResponse(payload={"detail": "Error: Ticker 'XYZ' not found"})])
    with pytest.raises(TiingoError, match="not found"):
        fetch(session)


def test_invalid_json_is_an_error_without_key():
    session = ScriptedSession([FakeResponse(payload=None, text=f"<html>{FAKE_KEY}</html>")])
    with pytest.raises(TiingoError, match="Invalid JSON") as info:
        fetch(session)
    assert FAKE_KEY not in str(info.value)


# --- HTTP errors and retries ----------------------------------------------------------------

def test_404_unknown_ticker_reports_detail_without_key():
    detail = f"Error: Ticker 'ZZZZ' not found (token {FAKE_KEY})"
    session = ScriptedSession([FakeResponse(404, payload={"detail": detail})])
    with pytest.raises(TiingoError) as info:
        fetch(session)
    message = str(info.value)
    assert message.startswith("HTTP 404")
    assert "Ticker 'ZZZZ' not found" in message and "SPY" in message
    assert FAKE_KEY not in message and FAKE_KEY not in repr(info.value)
    assert info.value.__cause__ is None
    assert len(session.calls) == 1


def test_401_bad_token_fails_immediately():
    session = ScriptedSession([FakeResponse(401, payload={"detail": "Invalid token."})])
    with pytest.raises(TiingoError, match=r"^HTTP 401 .*Invalid token\.") as info:
        fetch(session)
    assert FAKE_KEY not in str(info.value)
    assert len(session.calls) == 1


def test_4xx_without_json_uses_body_snippet():
    session = ScriptedSession([FakeResponse(400, payload=None, text="Bad request " + "x" * 1000)])
    with pytest.raises(TiingoError, match=r"^HTTP 400 .*Bad request") as info:
        fetch(session)
    assert len(str(info.value)) < 500


def test_429_retries_with_retry_after_then_succeeds():
    session = ScriptedSession([
        FakeResponse(429, payload={"detail": "rate limited"}, headers={"Retry-After": "7"}),
        FakeResponse(429, headers={"Retry-After": "3600"}),
        FakeResponse(429, headers={"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}),
        FakeResponse(payload=[row(T0)]),
    ])
    sleep = SleepRecorder()
    candles = fetch(session, sleep=sleep)
    assert len(candles) == 1
    assert sleep.delays == [7.0, 60.0, 4.0]  # honoured, capped at 60 s, then exponential backoff
    assert len(session.calls) == 4


def test_5xx_gives_up_after_max_retries():
    session = ScriptedSession([FakeResponse(503, text="unavailable")] * 4)
    sleep = SleepRecorder()
    with pytest.raises(TiingoError, match=r"after 4 attempts: HTTP 503") as info:
        fetch(session, sleep=sleep)
    assert sleep.delays == [1.0, 2.0, 4.0]
    assert len(session.calls) == 4
    assert FAKE_KEY not in str(info.value)


def test_max_retries_zero_makes_one_attempt():
    session = ScriptedSession([FakeResponse(500)])
    with pytest.raises(TiingoError, match="after 1 attempts"):
        fetch(session, max_retries=0)


def test_connection_error_is_retried_and_scrubbed():
    session = ScriptedSession([
        requests.ConnectionError(f"boom {FAKE_KEY}"),
        requests.Timeout("slow"),
        FakeResponse(payload=[row(T0)]),
    ])
    sleep = SleepRecorder()
    assert len(fetch(session, sleep=sleep)) == 1
    assert sleep.delays == [1.0, 2.0]


def test_connection_errors_give_up_without_key():
    session = ScriptedSession([requests.ConnectionError(f"boom {FAKE_KEY}")] * 2)
    with pytest.raises(TiingoError, match="ConnectionError") as info:
        fetch(session, sleep=SleepRecorder(), max_retries=1)
    assert FAKE_KEY not in str(info.value)
    assert info.value.__cause__ is None and info.value.__context__ is None


# --- key and symbol validation ------------------------------------------------------------

@pytest.mark.parametrize("key", [None, "", "   \n"])
def test_missing_key_explains_how_to_set_it(key):
    session = ScriptedSession([])
    with pytest.raises(TiingoError, match="TIINGO_API_KEY.*\\.env"):
        fetch_daily("SPY", T0, T0 + DAY, key=key, session=session, now_ms=NOW)
    assert session.calls == []


@pytest.mark.parametrize("key", ["abc\x00def", "abc\x1bdef", "abc def", "abc\tdef", "abcé"])
def test_key_with_control_or_space_chars_is_rejected_without_echo(key):
    session = ScriptedSession([])
    with pytest.raises(TiingoError) as info:
        fetch_daily("SPY", T0, T0 + DAY, key=key, session=session, now_ms=NOW)
    assert key not in str(info.value) and "abc" not in str(info.value)
    assert "TIINGO_API_KEY" in str(info.value)
    assert session.calls == []


@pytest.mark.parametrize("symbol", ["", "  ", "SPY/../x", "SP Y", "SPY?x=1"])
def test_invalid_symbol_is_rejected(symbol):
    with pytest.raises(ValueError):
        fetch_daily(symbol, T0, T0 + DAY, key=FAKE_KEY, session=ScriptedSession([]), now_ms=NOW)


def test_share_class_ticker_is_accepted():
    session = ScriptedSession([FakeResponse(payload=[])])
    fetch_daily("brk-b", T0, T0 + DAY, key=FAKE_KEY, session=session, now_ms=NOW)
    assert session.calls[0]["url"].endswith("/tiingo/daily/BRK-B/prices")


# --- download(source="tiingo") ------------------------------------------------------------

def test_download_tiingo_writes_daily_bars_to_store(tmp_path, monkeypatch):
    monkeypatch.setenv("TIINGO_API_KEY", FAKE_KEY)
    calls = []

    def fake_fetch(symbol, start_ms, end_ms, *, session=None, log=None):
        calls.append((symbol, start_ms, end_ms, session))
        log(f"{symbol} 1d: skipped 1 bad row from Tiingo")
        return [Candle(symbol, T0 + d * DAY, 100.0, 110.0, 95.0, 101.0, 5.0) for d in range(2)]

    monkeypatch.setattr(data, "fetch_daily", fake_fetch)
    session = object()
    lines = []
    with CandleStore(tmp_path / "m.db") as store:
        written = download(store, ["spy", " qqq "], "1d", T0, T0 + 5 * DAY, session=session,
                           log=lines.append, source="tiingo")
        assert written == {"SPY": 2, "QQQ": 2}
        assert len(store.load("SPY", "1d")) == 2 and len(store.load("QQQ", "1d")) == 2
        assert store.symbols("1h") == []
    assert calls == [("SPY", T0, T0 + 5 * DAY, session), ("QQQ", T0, T0 + 5 * DAY, session)]
    assert lines == ["SPY 1d: skipped 1 bad row from Tiingo", "SPY 1d: 2 bars (Tiingo, adjusted)",
                     "QQQ 1d: skipped 1 bad row from Tiingo", "QQQ 1d: 2 bars (Tiingo, adjusted)"]
    assert not any(FAKE_KEY in line for line in lines)


def test_download_tiingo_end_to_end_with_fake_session(tmp_path, monkeypatch):
    monkeypatch.setenv("TIINGO_API_KEY", FAKE_KEY)
    session = ScriptedSession([FakeResponse(payload=[row(T0), row(T0 + DAY)])])
    with CandleStore(tmp_path / "m.db") as store:
        written = download(store, ["spy"], "1d", T0, T0 + 2 * DAY, session=session,
                           log=lambda _line: None, source="tiingo")
        assert written == {"SPY": 2}
        assert store.load("SPY", "1d")[0] == Candle("SPY", T0, 100.0, 110.0, 95.0, 101.0, 2000.0)
    assert FAKE_KEY.encode() not in (tmp_path / "m.db").read_bytes()


@pytest.mark.parametrize("interval", ["1h", "4h", "1m", "1w"])
def test_download_tiingo_rejects_non_daily_intervals(interval, monkeypatch):
    monkeypatch.setattr(data, "fetch_daily", lambda *a, **k: pytest.fail("should not fetch"))
    with pytest.raises(ValueError, match="1d"):
        download(CandleStore(":memory:"), ["SPY"], interval, T0, T0 + DAY, source="tiingo")


def test_download_rejects_unknown_source(monkeypatch):
    monkeypatch.setattr(data, "fetch_klines", lambda *a, **k: pytest.fail("should not fetch"))
    with pytest.raises(ValueError, match="source"):
        download(CandleStore(":memory:"), ["SPY"], "1d", T0, T0 + DAY, source="yahoo")


def test_download_binance_path_unchanged_by_default(monkeypatch):
    calls = []

    def fake_klines(symbol, interval, start_ms, end_ms, session=None):
        calls.append((symbol, interval, start_ms, end_ms, session))
        return [Candle(symbol, T0, 1.0, 2.0, 0.5, 1.5, 3.0)]

    monkeypatch.setattr(data, "fetch_klines", fake_klines)
    monkeypatch.setattr(data, "fetch_daily", lambda *a, **k: pytest.fail("should not use Tiingo"))
    store = CandleStore(":memory:")
    lines = []
    assert download(store, ["btcusdt"], "1h", T0, T0 + DAY, log=lines.append) == {"BTCUSDT": 1}
    assert download(store, ["ethusdt"], "1h", T0, T0 + DAY, log=lines.append,
                    source="binance") == {"ETHUSDT": 1}
    assert calls == [("BTCUSDT", "1h", T0, T0 + DAY, None), ("ETHUSDT", "1h", T0, T0 + DAY, None)]
    assert lines == ["BTCUSDT 1h: 1 bars", "ETHUSDT 1h: 1 bars"]
