"""SQLite-backed storage for candles, keyed by (symbol, interval, open_time)."""
from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterable
from pathlib import Path

from sandbox.data.intervals import interval_ms
from sandbox.types import Candle

_SCHEMA = """
CREATE TABLE IF NOT EXISTS candles (
    symbol TEXT NOT NULL,
    interval TEXT NOT NULL,
    open_time INTEGER NOT NULL,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    volume REAL NOT NULL,
    PRIMARY KEY (symbol, interval, open_time)
)
"""

_FUNDING_SCHEMA = """
CREATE TABLE IF NOT EXISTS funding (
    symbol TEXT NOT NULL,
    time INTEGER NOT NULL,
    rate REAL NOT NULL,
    PRIMARY KEY (symbol, time)
)
"""

_MEMORY = ":memory:"


class CandleStore:
    """Persistent candle cache. Pass ":memory:" for a throwaway in-memory store."""

    def __init__(self, path: str | os.PathLike[str]):
        if os.fspath(path) != _MEMORY:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path)
        self._conn.execute(_SCHEMA)
        self._conn.execute(_FUNDING_SCHEMA)
        self._conn.commit()

    def upsert(self, interval: str, candles: Iterable[Candle]) -> int:
        """Insert or replace candles in one transaction; return the number of rows written."""
        interval_ms(interval)
        rows = [
            (c.symbol, interval, c.open_time, c.open, c.high, c.low, c.close, c.volume)
            for c in candles
        ]
        with self._conn:
            self._conn.executemany(
                "INSERT OR REPLACE INTO candles VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows
            )
        return len(rows)

    def load(
        self,
        symbol: str,
        interval: str,
        start_ms: int | None = None,
        end_ms: int | None = None,
    ) -> list[Candle]:
        """Candles with open_time in [start_ms, end_ms) (unbounded when None), oldest first."""
        interval_ms(interval)
        sql = (
            "SELECT symbol, open_time, open, high, low, close, volume FROM candles"
            " WHERE symbol = ? AND interval = ?"
        )
        params: list[object] = [symbol, interval]
        if start_ms is not None:
            sql += " AND open_time >= ?"
            params.append(start_ms)
        if end_ms is not None:
            sql += " AND open_time < ?"
            params.append(end_ms)
        sql += " ORDER BY open_time"
        return [Candle(*row) for row in self._conn.execute(sql, params)]

    def coverage(self, symbol: str, interval: str) -> tuple[int, int, int] | None:
        """(first open_time, last open_time, count) for a series, or None if it is empty."""
        interval_ms(interval)
        first, last, count = self._conn.execute(
            "SELECT MIN(open_time), MAX(open_time), COUNT(*) FROM candles"
            " WHERE symbol = ? AND interval = ?",
            (symbol, interval),
        ).fetchone()
        return None if count == 0 else (first, last, count)

    def symbols(self, interval: str) -> list[str]:
        """Sorted symbols that have at least one candle at `interval`."""
        interval_ms(interval)
        rows = self._conn.execute(
            "SELECT DISTINCT symbol FROM candles WHERE interval = ? ORDER BY symbol",
            (interval,),
        )
        return [symbol for (symbol,) in rows]

    def upsert_funding(self, symbol: str, rates: Iterable[tuple[int, float]]) -> int:
        """Insert or replace (time ms, rate) funding records of a perpetual future."""
        rows = [(symbol, int(t), float(r)) for t, r in rates]
        with self._conn:
            self._conn.executemany("INSERT OR REPLACE INTO funding VALUES (?, ?, ?)", rows)
        return len(rows)

    def load_funding(self, symbol: str, start_ms: int | None = None,
                     end_ms: int | None = None) -> list[tuple[int, float]]:
        """(time ms, rate) funding records in [start_ms, end_ms), oldest first ([] if none)."""
        sql = "SELECT time, rate FROM funding WHERE symbol = ?"
        params: list[object] = [symbol]
        if start_ms is not None:
            sql += " AND time >= ?"
            params.append(start_ms)
        if end_ms is not None:
            sql += " AND time < ?"
            params.append(end_ms)
        return [(t, r) for t, r in self._conn.execute(sql + " ORDER BY time", params)]

    def close(self) -> None:
        """Close the database connection."""
        self._conn.close()

    def __enter__(self) -> CandleStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
