"""Funding rates of Binance USDT-margined perpetual futures (public endpoint, no key).

Perpetual futures have no expiry; instead, every 8 hours (sometimes 4 or 1) longs pay shorts
the funding rate times their position's value (shorts pay longs when it is negative). It is
the main running cost of holding a leveraged or short position, so leveraged backtests charge
it. The first funding time of a symbol is also when its perpetual market opened.
"""
from __future__ import annotations

import time
from typing import Callable

import requests

FUTURES_URL = "https://fapi.binance.com"
PAGE = 1000


class FundingError(RuntimeError):
    pass


def fetch_funding(
    symbol: str,
    start_ms: int,
    end_ms: int,
    session: requests.Session | None = None,
    sleep: Callable[[float], None] = time.sleep,
    max_retries: int = 5,
) -> list[tuple[int, float]]:
    """(funding time ms, rate) pairs with time in [start_ms, end_ms), oldest first.

    Returns [] for a symbol that has no perpetual market. Raises FundingError on repeated
    network or server errors.
    """
    owns = session is None
    session = session or requests.Session()
    out: dict[int, float] = {}
    cursor = start_ms
    try:
        while cursor < end_ms:
            rows = _get(session, symbol, cursor, end_ms, sleep, max_retries)
            if not rows:
                break
            for row in rows:
                t, rate = int(row["fundingTime"]), float(row["fundingRate"])
                if start_ms <= t < end_ms:
                    out[t] = rate
            last = int(rows[-1]["fundingTime"])
            if len(rows) < PAGE or last + 1 <= cursor:
                break
            cursor = last + 1
            sleep(0.2)  # stay well inside the public rate limit
    finally:
        if owns:
            session.close()
    return sorted(out.items())


def _get(session, symbol, start_ms, end_ms, sleep, max_retries) -> list[dict]:
    params = {"symbol": symbol, "startTime": start_ms, "endTime": end_ms - 1, "limit": PAGE}
    for attempt in range(max_retries + 1):
        try:
            r = session.get(f"{FUTURES_URL}/fapi/v1/fundingRate", params=params, timeout=30)
        except requests.RequestException as e:
            if attempt == max_retries:
                raise FundingError(f"{symbol}: funding request failed ({type(e).__name__})") from None
            sleep(2.0 * 2 ** attempt)
            continue
        if r.status_code == 400:  # unknown symbol: no perpetual market
            return []
        if r.status_code in (418, 429) or r.status_code >= 500:
            if attempt == max_retries:
                raise FundingError(f"{symbol}: funding request failed with HTTP {r.status_code}")
            sleep(min(60.0, float(r.headers.get("Retry-After") or 2.0 * 2 ** attempt)))
            continue
        if r.status_code != 200:
            raise FundingError(f"{symbol}: funding request failed with HTTP {r.status_code}")
        data = r.json()
        if not isinstance(data, list):
            raise FundingError(f"{symbol}: unexpected funding reply")
        return data
    raise AssertionError("unreachable")
