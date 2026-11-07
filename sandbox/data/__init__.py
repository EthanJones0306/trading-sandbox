"""Market data: Binance and Tiingo downloads, SQLite candle store, synthetic data and alignment."""
from __future__ import annotations

from collections.abc import Callable, Sequence

import requests

from sandbox.data.binance import BASE_URL, BinanceError, fetch_klines
from sandbox.data.funding import FundingError, fetch_funding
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
    "fetch_funding",
    "FundingError",
    "download_funding",
    "fetch_klines",
    "generate_gbm",
    "interval_ms",
    "load_aligned",
    "load_universe",
    "parse_date",
]

DAY_MS = 86_400_000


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


def download_funding(
    store: CandleStore,
    symbols: Sequence[str],
    start_ms: int,
    end_ms: int,
    session: requests.Session | None = None,
    log: Callable[[str], None] = print,
) -> dict[str, int]:
    """Fetch each symbol's perpetual-futures funding history into `store`; rows written per symbol."""
    written: dict[str, int] = {}
    for symbol in (s.upper() for s in symbols):
        rates = fetch_funding(symbol, start_ms, end_ms, session=session)
        written[symbol] = store.upsert_funding(symbol, rates)
        log(f"{symbol} funding: {written[symbol]} rates" + ("" if rates else " (no perpetual market)"))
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


def load_universe(
    store: CandleStore,
    symbols: Sequence[str],
    interval: str,
    start_ms: int | None = None,
    end_ms: int | None = None,
    *,
    max_gap_days: float = 7.0,
) -> tuple[dict[str, list[Candle]], dict[str, list[bool]], list[str]]:
    """Load symbols that list (or stop trading) at different times, on the first symbol's clock.

    The first symbol (e.g. BTCUSDT or SPY) sets the timeline and must have a bar at every
    step. Every other symbol is padded onto that timeline: bars it really has are marked
    True in `listed`; the rest are flat placeholder bars at its nearest real price
    (its first open before it lists, its last close after), marked False, which agents
    never see and orders never fill on (see replay.Simulation's `listed`).

    A gap longer than `max_gap_days` ends a symbol's life: what follows is dropped, since it
    is usually a different token re-using the ticker (e.g. LUNAUSDT after the 2022 collapse).
    Symbols with no bars in range are left out. Returns (candles, listed, notes), where notes
    say what was left out or cut short.
    """
    if not symbols:
        raise ValueError("load_universe needs at least one symbol")
    clock = store.load(symbols[0], interval, start_ms, end_ms)
    if not clock:
        raise ValueError(f"No {interval} data in range for {symbols[0]} (the first symbol sets the clock)")
    times = [c.open_time for c in clock]
    on_clock = set(times)
    candles: dict[str, list[Candle]] = {symbols[0]: list(clock)}
    listed: dict[str, list[bool]] = {symbols[0]: [True] * len(times)}
    notes: list[str] = []
    for symbol in symbols[1:]:
        if symbol in candles:
            raise ValueError(f"{symbol} is listed twice")
        bars = [c for c in store.load(symbol, interval, start_ms, end_ms) if c.open_time in on_clock]
        if not bars:
            notes.append(f"{symbol}: no {interval} data in range, left out")
            continue
        life = [bars[0]]
        for prev, bar in zip(bars, bars[1:]):
            if bar.open_time - prev.open_time > max_gap_days * DAY_MS:
                notes.append(f"{symbol}: stops after {_day(prev.open_time)} (a gap of "
                             f"{(bar.open_time - prev.open_time) / DAY_MS:.0f} days; later bars ignored)")
                break
            life.append(bar)
        real = {c.open_time: c for c in life}
        series: list[Candle] = []
        mask: list[bool] = []
        last: Candle | None = None
        for t in times:
            bar = real.get(t)
            if bar is not None:
                series.append(bar)
                mask.append(True)
                last = bar
            else:
                price = last.close if last is not None else life[0].open
                series.append(Candle(symbol, t, price, price, price, price, 0.0))
                mask.append(False)
        candles[symbol] = series
        listed[symbol] = mask
    return candles, listed, notes


def _day(time_ms: int) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(time_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
