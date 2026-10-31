"""Deterministic synthetic candles (geometric Brownian motion) for offline tests and demos."""
from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence

from sandbox.data.intervals import bars_per_year, interval_ms
from sandbox.types import Candle

_WICK_SCALE = 0.5  # intrabar wick size, in units of the per-bar volatility
_BASE_VOLUME = 1_000.0
_VOLUME_LOG_STD = 0.5


def generate_gbm(
    symbols: Sequence[str],
    n_bars: int,
    interval: str = "1h",
    start_ms: int = 1_704_067_200_000,
    seed: int = 0,
    start_price: float | Mapping[str, float] = 100.0,
    annual_drift: float = 0.0,
    annual_vol: float = 0.6,
) -> dict[str, list[Candle]]:
    """Generate `n_bars` GBM candles per symbol, all sharing the same open_times.

    Same arguments always give identical output. Each symbol draws from its own
    random stream, seeded from `seed` and the symbol's position in `symbols`.
    """
    step = interval_ms(interval)
    if n_bars < 0:
        raise ValueError(f"n_bars must be >= 0, got {n_bars}")
    if annual_vol < 0:
        raise ValueError(f"annual_vol must be >= 0, got {annual_vol}")
    if len(set(symbols)) != len(symbols):
        raise ValueError(f"symbols must be unique, got {list(symbols)}")

    dt = 1.0 / bars_per_year(interval)
    log_drift = (annual_drift - 0.5 * annual_vol**2) * dt
    bar_vol = annual_vol * math.sqrt(dt)

    result: dict[str, list[Candle]] = {}
    for index, symbol in enumerate(symbols):
        rng = random.Random(f"{seed}/{index}")
        price = _start_price_for(symbol, start_price)
        candles = []
        for i in range(n_bars):
            open_ = price
            close = open_ * math.exp(log_drift + bar_vol * rng.gauss(0.0, 1.0))
            high = max(open_, close) * math.exp(_WICK_SCALE * bar_vol * abs(rng.gauss(0.0, 1.0)))
            low = min(open_, close) * math.exp(-_WICK_SCALE * bar_vol * abs(rng.gauss(0.0, 1.0)))
            volume = _BASE_VOLUME * math.exp(_VOLUME_LOG_STD * rng.gauss(0.0, 1.0))
            candles.append(Candle(symbol, start_ms + i * step, open_, high, low, close, volume))
            price = close
        result[symbol] = candles
    return result


def _start_price_for(symbol: str, start_price: float | Mapping[str, float]) -> float:
    """Resolve and validate the starting price for one symbol."""
    if isinstance(start_price, Mapping):
        if symbol not in start_price:
            raise ValueError(f"start_price has no entry for {symbol!r}")
        price = float(start_price[symbol])
    else:
        price = float(start_price)
    if not price > 0:
        raise ValueError(f"start_price for {symbol!r} must be > 0, got {price}")
    return price
