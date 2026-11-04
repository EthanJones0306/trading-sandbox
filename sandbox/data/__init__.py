"""Market data: Binance and Tiingo downloads, SQLite candle store, synthetic data and alignment."""
from __future__ import annotations

from collections.abc import Callable, Sequence

import requests

from sandbox.data.binance import BASE_URL, BinanceError, fetch_klines
from sandbox.data.intervals import INTERVAL_MS, bars_per_year, interval_ms, parse_date
from sandbox.data.store import CandleStore
from sandbox.data.synthetic import generate_gbm
from sandbox.data.tiingo import TiingoError, fetch_daily
from sandbox.types import Candle

__all__ = [
    "BASE_URL",
    "INTERVAL_MS",
    "BinanceError",
    "CandleStore",
    "TiingoError",
    "bars_per_year",
    "download",
    "fetch_daily",
    "fetch_klines",
    "generate_gbm",
    "interval_ms",
    "load_aligned",
    "parse_date",
]


def download(
    store: CandleStore,
    symbols: Sequence[str],
    interval: str,
    start_ms: int,
    end_ms: int,
    session: requests.Session | None = None,
    log: Callable[[str], None] = print,
    source: str = "binance",
) -> dict[str, int]:
    """Fetch closed bars for each symbol into `store`; return rows written per symbol.

    `source` is "binance" (crypto, any interval) or "tiingo" (stocks/ETFs, completed daily
    bars of split- and dividend-adjusted prices; `interval` must be "1d").
    """
    if source == "tiingo":
        return _download_tiingo(store, symbols, interval, start_ms, end_ms, session, log)
    if source != "binance":
        raise ValueError(f"Unknown data source {source!r}; expected 'binance' or 'tiingo'")
    written: dict[str, int] = {}
    for symbol in (s.upper() for s in symbols):
        candles = fetch_klines(symbol, interval, start_ms, end_ms, session=session)
        written[symbol] = store.upsert(interval, candles)
        log(f"{symbol} {interval}: {written[symbol]} bars")
    return written


def _download_tiingo(
    store: CandleStore,
    symbols: Sequence[str],
    interval: str,
    start_ms: int,
    end_ms: int,
    session: requests.Session | None,
    log: Callable[[str], None],
) -> dict[str, int]:
    if interval != "1d":
        raise ValueError(f"Tiingo provides daily bars only: use interval '1d', not {interval!r}")
    written: dict[str, int] = {}
    for symbol in (s.strip().upper() for s in symbols):
        # Adjusted prices are rescaled back through history after every dividend or split,
        # so refetch from the first stored bar too: a partial top-up would leave a fake jump.
        stored = store.coverage(symbol, "1d")
        first = min(start_ms, stored[0]) if stored else start_ms
        candles = fetch_daily(symbol, first, end_ms, session=session, log=log)
        written[symbol] = store.upsert("1d", candles)
        log(f"{symbol} 1d: {written[symbol]} bars (Tiingo, adjusted)")
    return written


def load_aligned(
    store: CandleStore,
    symbols: Sequence[str],
    interval: str,
    start_ms: int | None = None,
    end_ms: int | None = None,
) -> dict[str, list[Candle]]:
    """Load each symbol, keeping only open_times present for every symbol.

    All returned lists have identical timestamps, keyed in the order of `symbols`.
    Raises ValueError if any symbol has no data in the range.
    """
    if not symbols:
        raise ValueError("load_aligned needs at least one symbol")
    loaded = {s: store.load(s, interval, start_ms, end_ms) for s in symbols}
    missing = [s for s, candles in loaded.items() if not candles]
    if missing:
        raise ValueError(f"No {interval} data in range for: {', '.join(missing)}")
    common = set.intersection(*({c.open_time for c in candles} for candles in loaded.values()))
    return {s: [c for c in candles if c.open_time in common] for s, candles in loaded.items()}
