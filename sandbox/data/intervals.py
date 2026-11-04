"""Bar interval names, their lengths in milliseconds, and UTC date parsing."""
from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone

_MINUTE_MS = 60_000
_HOUR_MS = 60 * _MINUTE_MS
_DAY_MS = 24 * _HOUR_MS
_YEAR_MS = 365 * _DAY_MS

INTERVAL_MS: dict[str, int] = {
    "1m": _MINUTE_MS,
    "5m": 5 * _MINUTE_MS,
    "15m": 15 * _MINUTE_MS,
    "30m": 30 * _MINUTE_MS,
    "1h": _HOUR_MS,
    "4h": 4 * _HOUR_MS,
    "1d": _DAY_MS,
}

_DATE_FORMATS = ("%Y-%m-%d", "%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S")


def interval_ms(interval: str) -> int:
    """Length of one bar of `interval` in milliseconds."""
    try:
        return INTERVAL_MS[interval]
    except KeyError:
        valid = ", ".join(INTERVAL_MS)
        raise ValueError(f"Unknown interval {interval!r}; expected one of: {valid}") from None


def bars_per_year(interval: str) -> float:
    """Number of bars in a 365-day year (crypto trades around the clock)."""
    return _YEAR_MS / interval_ms(interval)


def parse_date(s: str) -> int:
    """Parse "YYYY-MM-DD", "YYYY-MM-DDTHH:MM" or "YYYY-MM-DDTHH:MM:SS" as UTC; return ms."""
    for fmt in _DATE_FORMATS:
        try:
            parsed = datetime.strptime(s, fmt)
        except ValueError:
            continue
        return int(parsed.replace(tzinfo=timezone.utc).timestamp()) * 1000
    raise ValueError(
        f"Invalid date {s!r}; expected YYYY-MM-DD, YYYY-MM-DDTHH:MM or YYYY-MM-DDTHH:MM:SS (UTC)"
    )



def calendar(times: Sequence[int]) -> tuple[float, float]:
    """(bars per day, bars per year) measured from bar open times, oldest first.

    Bars per day comes from the median gap between bars, so weekends and holidays don't
    distort it: hourly bars give 24, daily bars give 1 whether or not markets close.
    Bars per year is 365 x bars per day for an unbroken series (crypto trades around the
    clock); a series with closures (stocks: weekends, holidays) is counted per 365-day year
    instead, which gives about 252 for US daily bars. Needs at least 2 bars.
    """
    if len(times) < 2:
        raise ValueError("need at least 2 bars to measure a calendar")
    gaps = sorted(b - a for a, b in zip(times, times[1:]))
    if gaps[0] <= 0:
        raise ValueError("bar times must be strictly increasing")
    median = gaps[(len(gaps) - 1) // 2]  # lower median: a weekend gap never sets the bar spacing
    per_day = _DAY_MS / median
    if gaps[0] == gaps[-1]:
        return per_day, 365 * per_day
    years = (times[-1] - times[0]) / _YEAR_MS
    return per_day, (len(times) - 1) / years
