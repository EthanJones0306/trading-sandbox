"""Download closed spot klines (candles) from Binance's public market-data mirror."""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import requests

from sandbox.data.intervals import interval_ms
from sandbox.types import Candle

BASE_URL = "https://data-api.binance.vision"
KLINES_PATH = "/api/v3/klines"
PAGE_LIMIT = 1000
REQUEST_TIMEOUT_S = 30.0
BACKOFF_BASE_S = 1.0
BACKOFF_MAX_S = 60.0
_RETRY_STATUSES = frozenset({418, 429})


class BinanceError(RuntimeError):
    """A klines request failed permanently or exhausted its retries."""


def fetch_klines(
    symbol: str,
    interval: str,
    start_ms: int,
    end_ms: int,
    session: requests.Session | None = None,
    now_ms: int | None = None,
    sleep: Callable[[float], None] = time.sleep,
    max_retries: int = 5,
) -> list[Candle]:
    """Fetch closed bars of `symbol` whose open_time is in [start_ms, end_ms).

    Bars still open at `now_ms` (default: now) are dropped. The result is
    deduplicated by open_time and sorted ascending.
    """
    step = interval_ms(interval)
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    owns_session = session is None
    if session is None:
        session = requests.Session()
    try:
        rows = _fetch_rows(session, symbol, interval, step, start_ms, end_ms, sleep, max_retries)
    finally:
        if owns_session:
            session.close()

    by_open_time: dict[int, Candle] = {}
    for row in rows:
        candle = _to_candle(symbol, row)
        closed = candle.open_time + step <= now_ms
        if closed and start_ms <= candle.open_time < end_ms:
            by_open_time[candle.open_time] = candle
    return [by_open_time[t] for t in sorted(by_open_time)]


def _fetch_rows(
    session: requests.Session,
    symbol: str,
    interval: str,
    step: int,
    start_ms: int,
    end_ms: int,
    sleep: Callable[[float], None],
    max_retries: int,
) -> list[list[Any]]:
    """Page through the klines endpoint and return every raw row received."""
    rows: list[list[Any]] = []
    cursor = start_ms
    while cursor < end_ms:
        params = {
            "symbol": symbol,
            "interval": interval,
            "startTime": cursor,
            "endTime": end_ms - 1,  # Binance treats endTime as inclusive
            "limit": PAGE_LIMIT,
        }
        page = _get_json(session, params, sleep, max_retries)
        if not page:
            break
        rows.extend(page)
        next_cursor = int(page[-1][0]) + step
        if next_cursor <= cursor or len(page) < PAGE_LIMIT:
            break
        cursor = next_cursor
    return rows


def _get_json(
    session: requests.Session,
    params: dict[str, Any],
    sleep: Callable[[float], None],
    max_retries: int,
) -> Any:
    """GET the klines endpoint, retrying rate limits, 5xx and network errors.

    Makes at most `max_retries + 1` attempts before raising BinanceError.
    """
    url = BASE_URL + KLINES_PATH
    attempt = 0
    while True:
        retry_after: float | None = None
        try:
            response = session.get(url, params=params, timeout=REQUEST_TIMEOUT_S)
        except (requests.ConnectionError, requests.Timeout) as exc:
            problem = f"{type(exc).__name__}: {exc}"
        else:
            status = response.status_code
            if status == 200:
                return response.json()
            if status not in _RETRY_STATUSES and status < 500:
                raise BinanceError(f"HTTP {status} for {params}: {response.text}")
            problem = f"HTTP {status}"
            retry_after = _parse_retry_after(response.headers.get("Retry-After"))
        if attempt >= max_retries:
            raise BinanceError(f"Giving up after {attempt + 1} attempts for {params}: {problem}")
        delay = retry_after if retry_after is not None else BACKOFF_BASE_S * 2**attempt
        sleep(min(delay, BACKOFF_MAX_S))
        attempt += 1


def _parse_retry_after(value: str | None) -> float | None:
    """Seconds from a numeric Retry-After header, or None if absent or non-numeric."""
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        return None
    return seconds if seconds >= 0 else None


def _to_candle(symbol: str, row: list[Any]) -> Candle:
    """Convert a raw Binance kline row into a Candle."""
    return Candle(
        symbol=symbol,
        open_time=int(row[0]),
        open=float(row[1]),
        high=float(row[2]),
        low=float(row[3]),
        close=float(row[4]),
        volume=float(row[5]),
    )
