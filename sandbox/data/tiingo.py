"""Download completed daily stock/ETF bars from Tiingo's end-of-day prices API.

Prices are Tiingo's ADJUSTED series (adjOpen/adjHigh/adjLow/adjClose/adjVolume). Adjusted
prices fold every split and cash dividend into the history, so a backtest that holds a
stock earns its total return and never sees a fake crash on a split or ex-dividend date.
Raw prices would understate a buy-and-hold return by the dividend yield and turn a 4:1
split into a -75% bar. Tiingo recomputes the adjusted history whenever a new dividend or
split occurs, so re-downloading a symbol rewrites its older bars with the new factors.

The API key is sent only in the Authorization header. It is never put in a URL, an
exception message, a log line or a stored Candle.
"""
from __future__ import annotations

import math
import os
import re
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

import requests

from sandbox.data.intervals import interval_ms
from sandbox.types import Candle

TIINGO_URL = "https://api.tiingo.com"
DAILY_PATH = "/tiingo/daily/{ticker}/prices"
KEY_ENV = "TIINGO_API_KEY"
REQUEST_TIMEOUT_S = 30.0
BACKOFF_BASE_S = 1.0
BACKOFF_MAX_S = 60.0
_DAY_MS = interval_ms("1d")
_DETAIL_MAX_CHARS = 300
_RETRY_EXCEPTIONS = (
    requests.ConnectionError,
    requests.Timeout,
    requests.exceptions.ChunkedEncodingError,
)
# Tiingo tickers are letters/digits with "-" or "." for share classes (e.g. BRK-B).
_TICKER = re.compile(r"^[A-Z0-9][A-Z0-9.\-]*$")
_PRICE_FIELDS = ("adjOpen", "adjHigh", "adjLow", "adjClose")


class TiingoError(RuntimeError):
    """A Tiingo request failed permanently, exhausted its retries, or has no usable key."""


def fetch_daily(
    symbol: str,
    start_ms: int,
    end_ms: int,
    *,
    key: str | None = None,
    session: requests.Session | None = None,
    sleep: Callable[[float], None] = time.sleep,
    max_retries: int = 3,
    now_ms: int | None = None,
    log: Callable[[str], None] | None = None,
) -> list[Candle]:
    """Fetch completed daily bars of `symbol` whose date (00:00 UTC) is in [start_ms, end_ms).

    `key` defaults to the TIINGO_API_KEY environment variable. A bar dated on or after the
    current UTC date (`now_ms`, default now) is dropped because it may still be forming.
    Rows with missing, non-positive or inconsistent prices are skipped; when any are,
    `log` (if given) receives one line saying how many. The result is deduplicated by
    date and sorted ascending. One request covers the whole range.
    """
    ticker = _normalise_ticker(symbol)
    api_key = _resolve_key(key)
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    today_ms = now_ms // _DAY_MS * _DAY_MS
    stop_ms = min(end_ms, today_ms)  # exclusive; nothing on or after today is complete
    first_ms = -(-start_ms // _DAY_MS) * _DAY_MS  # first midnight >= start_ms
    if first_ms >= stop_ms:
        return []

    params = {
        "startDate": _iso_date(first_ms),
        "endDate": _iso_date(stop_ms - 1),  # Tiingo's endDate is inclusive
        "format": "json",
    }
    owns_session = session is None
    if session is None:
        session = requests.Session()
    try:
        rows = _get_rows(session, ticker, params, api_key, sleep, max_retries)
    finally:
        if owns_session:
            session.close()

    by_open_time: dict[int, Candle] = {}
    skipped = 0
    for row in rows:
        candle = _to_candle(ticker, row)
        if candle is None:
            skipped += 1
        elif start_ms <= candle.open_time < stop_ms:
            by_open_time[candle.open_time] = candle
    if skipped and log is not None:
        log(f"{ticker} 1d: skipped {skipped} bad row{'s' if skipped != 1 else ''} from Tiingo")
    return [by_open_time[t] for t in sorted(by_open_time)]


def _normalise_ticker(symbol: str) -> str:
    ticker = symbol.strip().upper()
    if not _TICKER.match(ticker):
        raise ValueError(f"Invalid Tiingo ticker {symbol!r}; expected letters, digits, '-' or '.'")
    return ticker


def _resolve_key(key: str | None) -> str:
    """The API key to use, stripped; raises TiingoError (never echoing the key) if unusable."""
    if key is None:
        key = os.environ.get(KEY_ENV)
    key = (key or "").strip()
    if not key:
        raise TiingoError(f"No Tiingo API key: set {KEY_ENV} in .env (or the environment)")
    if any(ch.isspace() or not ch.isprintable() or not ch.isascii() for ch in key):
        raise TiingoError(
            f"The Tiingo API key contains whitespace, control or non-ASCII characters;"
            f" check {KEY_ENV} in .env"
        )
    return key


def _get_rows(
    session: requests.Session,
    ticker: str,
    params: dict[str, str],
    key: str,
    sleep: Callable[[float], None],
    max_retries: int,
) -> list[Any]:
    """GET the daily prices endpoint, retrying 429, 5xx and network errors.

    Makes at most `max_retries + 1` attempts before raising TiingoError.
    """
    url = TIINGO_URL + DAILY_PATH.format(ticker=ticker)
    headers = {"Authorization": f"Token {key}", "Accept": "application/json"}
    what = f"Tiingo {ticker} {params['startDate']}..{params['endDate']}"
    attempt = 0
    while True:
        retry_after: float | None = None
        try:
            response = session.get(url, params=params, headers=headers, timeout=REQUEST_TIMEOUT_S)
        except _RETRY_EXCEPTIONS as exc:
            problem = _scrub(f"{type(exc).__name__}: {exc}", key)
        else:
            status = response.status_code
            if status == 200:
                return _parse_rows(response, what, key)
            if status != 429 and status < 500:
                raise TiingoError(f"HTTP {status} from {what}: {_detail(response, key)}")
            problem = f"HTTP {status}: {_detail(response, key)}"
            retry_after = _parse_retry_after(response.headers.get("Retry-After"))
        if attempt >= max_retries:
            raise TiingoError(f"Giving up on {what} after {attempt + 1} attempts: {problem}")
        delay = retry_after if retry_after is not None else BACKOFF_BASE_S * 2**attempt
        sleep(min(delay, BACKOFF_MAX_S))
        attempt += 1


def _parse_rows(response: requests.Response, what: str, key: str) -> list[Any]:
    try:
        payload = response.json()
    except ValueError:
        raise TiingoError(f"Invalid JSON from {what}: {_snippet(response, key)}") from None
    if isinstance(payload, dict) and "detail" in payload:
        raise TiingoError(f"Tiingo error for {what}: {_scrub(str(payload['detail']), key)}")
    if not isinstance(payload, list):
        raise TiingoError(f"Unexpected response from {what}: expected a JSON list")
    return payload


def _detail(response: requests.Response, key: str) -> str:
    """Tiingo's {"detail": ...} message, else a short snippet of the body; key scrubbed."""
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if isinstance(payload, dict) and payload.get("detail") is not None:
        return _scrub(str(payload["detail"]), key)[:_DETAIL_MAX_CHARS]
    return _snippet(response, key)


def _snippet(response: requests.Response, key: str) -> str:
    text = _scrub(str(getattr(response, "text", "") or ""), key).strip()
    return text[:_DETAIL_MAX_CHARS] or "(empty body)"


def _scrub(text: str, key: str) -> str:
    return text.replace(key, "***") if key else text


def _parse_retry_after(value: str | None) -> float | None:
    """Seconds from a numeric Retry-After header, or None if absent or non-numeric."""
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def _iso_date(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")


def _to_candle(ticker: str, row: Any) -> Candle | None:
    """Convert a Tiingo row to a Candle of adjusted prices, or None if the row is unusable."""
    if not isinstance(row, dict):
        return None
    open_time = _date_ms(row.get("date"))
    prices = [_number(row.get(field)) for field in _PRICE_FIELDS]
    volume = _number(row.get("adjVolume"))
    if open_time is None or volume is None or volume < 0:
        return None
    if any(p is None or p <= 0 for p in prices):
        return None
    open_, high, low, close = prices
    if high < max(open_, close) or low > min(open_, close):
        return None
    return Candle(ticker, open_time, open_, high, low, close, volume)


def _date_ms(value: Any) -> int | None:
    """ms at 00:00 UTC of a Tiingo date such as "2026-10-26T00:00:00.000Z"."""
    if not isinstance(value, str) or (len(value) > 10 and value[10] not in "T "):
        return None
    try:
        day = datetime.strptime(value[:10], "%Y-%m-%d")
    except ValueError:
        return None
    return int(day.replace(tzinfo=timezone.utc).timestamp()) * 1000


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None
