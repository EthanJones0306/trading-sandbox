"""Bar interval names, their lengths in milliseconds, and UTC date parsing."""
from __future__ import annotations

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
