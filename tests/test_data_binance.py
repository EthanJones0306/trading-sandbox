"""fetch_klines against a fake HTTP session; nothing here touches the network."""
import pytest
import requests

from sandbox.data import binance
from sandbox.data.binance import BASE_URL, KLINES_PATH, BinanceError, fetch_klines
from sandbox.types import Candle

HOUR = 3_600_000
T0 = 1_704_067_200_000  # 2024-01-01 00:00 UTC
FAR_FUTURE = T0 + 10_000 * HOUR


class FakeResponse:
    def __init__(self, status_code=200, payload=None, headers=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.text = text

    def json(self):
        return self._payload


class ScriptedSession:
    """Returns pre-scripted responses (or raises exceptions) in order, recording each call."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append({"url": url, "params": dict(params), "timeout": timeout})
        response = self._responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class KlinesServer:
    """Simulates Binance pagination over hourly bars in [first, last_exclusive)."""

    def __init__(self, first, last_exclusive):
        self.first = first
        self.last_exclusive = last_exclusive
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append({"url": url, "params": dict(params), "timeout": timeout})
        start = max(params["startTime"], self.first)
        start += (-(start - self.first)) % HOUR  # first bar opening at or after startTime
        end_inclusive = min(params["endTime"], self.last_exclusive - 1)
        rows = []
        t = start
        while t <= end_inclusive and len(rows) < params["limit"]:
            rows.append(kline(t))
            t += HOUR
        return FakeResponse(payload=rows)


def kline(open_time, close=100.0):
    """A raw Binance kline row (strings for prices, as the API returns)."""
    return [
        open_time, "100.0", "110.5", "95.25", str(close), "12.5",
        open_time + HOUR - 1, "1250.0", 42, "6.0", "600.0", "0",
    ]


def no_sleep(_seconds):
    raise AssertionError("sleep should not be called")


class SleepRecorder:
    def __init__(self):
        self.delays = []

    def __call__(self, seconds):
        self.delays.append(seconds)


def test_converts_rows_to_candles():
    session = ScriptedSession([FakeResponse(payload=[kline(T0, close=101.5)])])
    candles = fetch_klines("BTCUSDT", "1h", T0, T0 + HOUR, session=session,
                           now_ms=FAR_FUTURE, sleep=no_sleep)
    assert candles == [Candle("BTCUSDT", T0, 100.0, 110.5, 95.25, 101.5, 12.5)]
    call = session.calls[0]
    assert call["url"] == BASE_URL + KLINES_PATH == "https://data-api.binance.vision/api/v3/klines"
    assert call["timeout"] is not None


def test_paginates_across_multiple_pages():
    n_bars = 2_500
    server = KlinesServer(T0, T0 + n_bars * HOUR)
    candles = fetch_klines("BTCUSDT", "1h", T0, T0 + n_bars * HOUR, session=server,
                           now_ms=FAR_FUTURE, sleep=no_sleep)
    assert [c.open_time for c in candles] == [T0 + i * HOUR for i in range(n_bars)]
    starts = [call["params"]["startTime"] for call in server.calls]
    assert starts == [T0, T0 + 1000 * HOUR, T0 + 2000 * HOUR]
    assert all(call["params"]["limit"] == 1000 for call in server.calls)
    assert all(call["params"]["symbol"] == "BTCUSDT" for call in server.calls)
    assert all(call["params"]["interval"] == "1h" for call in server.calls)


def test_exactly_full_last_page_stops_at_end_ms():
    server = KlinesServer(T0, T0 + 5_000 * HOUR)
    candles = fetch_klines("BTCUSDT", "1h", T0, T0 + 2000 * HOUR, session=server,
                           now_ms=FAR_FUTURE, sleep=no_sleep)
    assert len(candles) == 2000
    assert len(server.calls) == 2  # no third request once the cursor reaches end_ms


def test_stops_when_page_is_empty():
    server = KlinesServer(T0, T0 + 1000 * HOUR)  # exchange has exactly one full page
    candles = fetch_klines("BTCUSDT", "1h", T0, T0 + 3000 * HOUR, session=server,
                           now_ms=FAR_FUTURE, sleep=no_sleep)
    assert len(candles) == 1000
    assert len(server.calls) == 2


def test_stops_when_page_does_not_advance():
    stuck_page = [kline(T0)] * 1000  # a full page that never moves past T0
    session = ScriptedSession([FakeResponse(payload=stuck_page)] * 2)
    candles = fetch_klines("BTCUSDT", "1h", T0 + HOUR, T0 + 5000 * HOUR, session=session,
                           now_ms=FAR_FUTURE, sleep=no_sleep)
    assert candles == []  # T0 is before start_ms, so it is filtered out
    assert len(session.calls) == 1


def test_end_time_is_end_ms_minus_one():
    server = KlinesServer(T0, T0 + 100 * HOUR)
    end_ms = T0 + 10 * HOUR
    candles = fetch_klines("BTCUSDT", "1h", T0, end_ms, session=server,
                           now_ms=FAR_FUTURE, sleep=no_sleep)
    assert server.calls[0]["params"]["endTime"] == end_ms - 1
    assert candles[-1].open_time == end_ms - HOUR  # bar opening at end_ms is excluded


def test_drops_bars_outside_range_and_duplicates():
    rows = [kline(T0 - HOUR), kline(T0), kline(T0, close=105.0), kline(T0 + HOUR), kline(T0 + 2 * HOUR)]
    session = ScriptedSession([FakeResponse(payload=rows)])
    candles = fetch_klines("BTCUSDT", "1h", T0, T0 + 2 * HOUR, session=session,
                           now_ms=FAR_FUTURE, sleep=no_sleep)
    assert [c.open_time for c in candles] == [T0, T0 + HOUR]
    assert candles[0].close == 105.0  # later duplicate wins


def test_drops_unclosed_final_bar():
    server = KlinesServer(T0, T0 + 100 * HOUR)
    now_ms = T0 + 5 * HOUR + 30 * 60_000  # halfway through the bar opening at T0 + 5h
    candles = fetch_klines("BTCUSDT", "1h", T0, T0 + 100 * HOUR, session=server,
                           now_ms=now_ms, sleep=no_sleep)
    assert [c.open_time for c in candles] == [T0 + i * HOUR for i in range(5)]


def test_bar_closing_exactly_at_now_is_kept():
    server = KlinesServer(T0, T0 + 100 * HOUR)
    candles = fetch_klines("BTCUSDT", "1h", T0, T0 + 100 * HOUR, session=server,
                           now_ms=T0 + 3 * HOUR, sleep=no_sleep)
    assert [c.open_time for c in candles] == [T0, T0 + HOUR, T0 + 2 * HOUR]


def test_empty_range_makes_no_request():
    session = ScriptedSession([])
    assert fetch_klines("BTCUSDT", "1h", T0, T0, session=session, sleep=no_sleep) == []
    assert session.calls == []


def test_retries_429_respecting_retry_after_then_succeeds():
    sleeper = SleepRecorder()
    session = ScriptedSession([
        FakeResponse(429, headers={"Retry-After": "7"}),
        FakeResponse(payload=[kline(T0)]),
    ])
    candles = fetch_klines("BTCUSDT", "1h", T0, T0 + HOUR, session=session,
                           now_ms=FAR_FUTURE, sleep=sleeper)
    assert len(candles) == 1
    assert sleeper.delays == [7.0]
    assert len(session.calls) == 2


def test_retries_5xx_418_and_network_errors_with_exponential_backoff():
    sleeper = SleepRecorder()
    session = ScriptedSession([
        FakeResponse(503),
        requests.ConnectionError("reset"),
        FakeResponse(418, headers={"Retry-After": "soon"}),  # non-numeric: falls back
        requests.Timeout("slow"),
        FakeResponse(payload=[kline(T0)]),
    ])
    candles = fetch_klines("BTCUSDT", "1h", T0, T0 + HOUR, session=session,
                           now_ms=FAR_FUTURE, sleep=sleeper)
    assert len(candles) == 1
    base = binance.BACKOFF_BASE_S
    assert sleeper.delays == [base, base * 2, base * 4, base * 8]


def test_backoff_is_capped():
    sleeper = SleepRecorder()
    session = ScriptedSession([FakeResponse(429, headers={"Retry-After": "3600"}),
                               FakeResponse(payload=[])])
    fetch_klines("BTCUSDT", "1h", T0, T0 + HOUR, session=session, now_ms=FAR_FUTURE, sleep=sleeper)
    assert sleeper.delays == [binance.BACKOFF_MAX_S]


def test_gives_up_after_max_retries():
    sleeper = SleepRecorder()
    session = ScriptedSession([FakeResponse(500)] * 4)
    with pytest.raises(BinanceError, match="Giving up after 4 attempts"):
        fetch_klines("BTCUSDT", "1h", T0, T0 + HOUR, session=session,
                     now_ms=FAR_FUTURE, sleep=sleeper, max_retries=3)
    assert len(session.calls) == 4
    assert len(sleeper.delays) == 3


def test_bad_request_fails_immediately_with_body():
    body = '{"code":-1121,"msg":"Invalid symbol."}'
    session = ScriptedSession([FakeResponse(400, text=body)])
    with pytest.raises(BinanceError, match="Invalid symbol") as excinfo:
        fetch_klines("NOPE", "1h", T0, T0 + HOUR, session=session, sleep=no_sleep)
    assert "400" in str(excinfo.value)
    assert len(session.calls) == 1


def test_unknown_interval_raises_before_any_request():
    session = ScriptedSession([])
    with pytest.raises(ValueError):
        fetch_klines("BTCUSDT", "2h", T0, T0 + HOUR, session=session, sleep=no_sleep)
    assert session.calls == []
