"""Technical indicators over plain lists of floats (oldest first).

Each indicator returns None when there is not enough data, and raises ValueError
for a window that is not an integer of the minimum size (1, or 2 for a sample stdev).
"""
from __future__ import annotations

import math
from statistics import fmean, pstdev, stdev
from typing import Sequence

from sandbox.types import Candle, MarketSnapshot


def daily_closes(history: Sequence[Candle], bars_per_day: float, n_days: int) -> list[float]:
    """One close per day, oldest first, ending with the latest close; at most `n_days` values.

    Steps back round(bars_per_day) bars at a time (at least 1) from the latest bar.
    """
    step = max(1, round(bars_per_day))
    picks = [history[i].close for i in range(len(history) - 1, -1, -step)][:n_days]
    return picks[::-1]


def recent_daily_closes(market: MarketSnapshot, symbol: str, bars_per_day: float, n_days: int) -> list[float]:
    """The last `n_days` daily closes of `symbol`, fetching only the bars they need."""
    step = max(1, round(bars_per_day))
    return daily_closes(market.history(symbol, (n_days - 1) * step + 1), bars_per_day, n_days)


def sma(values: Sequence[float], n: int) -> float | None:
    """Mean of the last `n` values."""
    check_window(n)
    return fmean(values[-n:]) if len(values) >= n else None


def ema_series(values: Sequence[float], n: int) -> list[float] | None:
    """Exponential moving average of every value, alpha = 2 / (n + 1), seeded with the first value.

    Needs at least `n` values.
    """
    check_window(n)
    if len(values) < n:
        return None
    alpha = 2.0 / (n + 1)
    out = [float(values[0])]
    for value in values[1:]:
        out.append(out[-1] + alpha * (value - out[-1]))
    return out


def rsi(values: Sequence[float], n: int = 14) -> float | None:
    """Wilder's RSI of the latest value. Needs n + 1 values.

    The first average gain/loss is the plain mean of the first n changes; later ones use
    Wilder's smoothing, avg = (avg * (n - 1) + change) / n. Returns 100 when there were
    no losses, and 50 when prices did not move at all.
    """
    check_window(n)
    if len(values) < n + 1:
        return None
    changes = [b - a for a, b in zip(values, values[1:])]
    avg_gain = fmean(max(c, 0.0) for c in changes[:n])
    avg_loss = fmean(max(-c, 0.0) for c in changes[:n])
    for c in changes[n:]:
        avg_gain = (avg_gain * (n - 1) + max(c, 0.0)) / n
        avg_loss = (avg_loss * (n - 1) + max(-c, 0.0)) / n
    if avg_loss == 0:
        return 50.0 if avg_gain == 0 else 100.0
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)


def bollinger(values: Sequence[float], n: int = 20, n_std: float = 2.0) -> tuple[float, float, float] | None:
    """(lower, mid, upper) bands over the last `n` values: mean -/+ n_std population stdevs."""
    check_window(n)
    if len(values) < n:
        return None
    window = values[-n:]
    mid = fmean(window)
    width = n_std * pstdev(window)
    return mid - width, mid, mid + width


def macd(values: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9) -> tuple[float, float] | None:
    """Latest (MACD line, signal line). Needs at least slow + signal values.

    MACD line = EMA(fast) - EMA(slow) of the values; signal line = EMA(signal) of the MACD line.
    """
    for n in (fast, slow, signal):
        check_window(n)
    if fast >= slow:
        raise ValueError(f"fast must be < slow, got fast={fast}, slow={slow}")
    if len(values) < slow + signal:
        return None
    line = [f - s for f, s in zip(ema_series(values, fast), ema_series(values, slow))]
    return line[-1], ema_series(line, signal)[-1]


def total_return(values: Sequence[float], n: int) -> float | None:
    """Return over the last `n` steps: values[-1] / values[-1 - n] - 1. Needs n + 1 values."""
    check_window(n)
    return values[-1] / values[-1 - n] - 1.0 if len(values) >= n + 1 else None


def daily_volatility(values: Sequence[float], n: int) -> float | None:
    """Sample stdev of the last `n` log returns (not annualised). Needs n >= 2 and n + 1 values."""
    check_window(n, minimum=2)
    if len(values) < n + 1:
        return None
    window = values[-n - 1:]
    return stdev([math.log(b / a) for a, b in zip(window, window[1:])])


def check_window(n: int, minimum: int = 1, label: str = "window") -> None:
    """Raise ValueError unless `n` is an integer >= `minimum` (shared with the strategies)."""
    if not isinstance(n, int) or isinstance(n, bool) or n < minimum:
        raise ValueError(f"{label} must be an integer >= {minimum}, got {n!r}")
