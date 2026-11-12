"""Ethan's trades: a log of your own paper trades, at live prices.

Each trade is recorded at the live price at the moment it is logged (Tiingo for stocks and
ETFs, Binance for crypto pairs ending in USDT), so a trade can never be backdated or priced
with hindsight. Opens and closes are appended to a ledger (data/manual/trades.jsonl) and
never edited. Positions are marked to the latest price for open P&L.

Fake money only: nothing here talks to a broker.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Callable

import requests

DEFAULT_LEDGER = "data/manual/trades.jsonl"
SYMBOL = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,14}$")
FEE_BPS = {"stock": 2.0, "crypto": 15.0}  # costs per side: commission-free stocks (spread only); crypto fee + slippage
MAX_NOTIONAL = 10_000_000
_lock = threading.Lock()


class TradeError(ValueError):
    """A trade that can't be logged (bad input, unknown symbol, no price)."""


def asset_class(symbol: str) -> str:
    return "crypto" if symbol.endswith("USDT") else "stock"


def live_price(symbol: str, session=None) -> dict:
    """{"price", "time" (ms), "source"} for a stock/ETF ticker (Tiingo IEX) or a crypto pair (Binance)."""
    session = session or requests
    if asset_class(symbol) == "crypto":
        r = session.get("https://data-api.binance.vision/api/v3/ticker/price", params={"symbol": symbol}, timeout=15)
        if r.status_code == 400:
            raise TradeError(f"{symbol} is not a Binance spot pair")
        r.raise_for_status()
        return {"price": float(r.json()["price"]), "time": int(time.time() * 1000), "source": "Binance"}
    key = os.environ.get("TIINGO_API_KEY", "").strip()
    if not key:
        raise TradeError("stock prices need TIINGO_API_KEY in .env")
    r = session.get("https://api.tiingo.com/iex/", params={"tickers": symbol, "token": key}, timeout=15)
    r.raise_for_status()
    rows = r.json()
    if not rows:
        raise TradeError(f"no price for {symbol}: is it a US stock or ETF ticker?")
    row = rows[0]
    price = row.get("last") or row.get("tngoLast") or row.get("prevClose")
    if not price:
        raise TradeError(f"no price for {symbol} right now")
    stamp = row.get("timestamp")
    when = int(time.time() * 1000)
    if stamp:
        try:
            from datetime import datetime
            when = int(datetime.fromisoformat(stamp[:26] + stamp[-6:] if len(stamp) > 32 else stamp).timestamp() * 1000)
        except ValueError:
            pass
    return {"price": float(price), "time": when, "source": "Tiingo IEX"}


def live_prices(symbols, session=None) -> dict[str, dict]:
    """Quotes for several symbols: all the stocks in one Tiingo request, crypto one by one (Binance)."""
    session = session or requests
    out: dict[str, dict] = {}
    stocks = sorted({s for s in symbols if asset_class(s) == "stock"})
    if stocks:
        key = os.environ.get("TIINGO_API_KEY", "").strip()
        if not key:
            raise TradeError("stock prices need TIINGO_API_KEY in .env")
        r = session.get("https://api.tiingo.com/iex/", params={"tickers": ",".join(stocks), "token": key}, timeout=15)
        r.raise_for_status()
        now = int(time.time() * 1000)
        for row in r.json():
            price = row.get("last") or row.get("tngoLast") or row.get("prevClose")
            if price:
                out[str(row["ticker"]).upper()] = {"price": float(price), "time": now, "source": "Tiingo IEX"}
    for s in symbols:
        if asset_class(s) == "crypto" and s not in out:
            out[s] = live_price(s, session)
    return out


def read(path: str | os.PathLike) -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue  # a half-written line
    return out


def _append(path: str | os.PathLike, record: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, allow_nan=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


def _number(value, label: str, positive: bool = True) -> float | None:
    if value in (None, ""):
        return None
    try:
        x = float(value)
    except (TypeError, ValueError):
        raise TradeError(f"{label} must be a number") from None
    if x != x or x in (float("inf"), float("-inf")) or (positive and x <= 0):
        raise TradeError(f"{label} must be a positive number")
    return x


def open_trade(path: str | os.PathLike, *, symbol: str, side: str, amount: float, note: str = "",
               stop: float | None = None, target: float | None = None,
               price_of: Callable[[str], dict] | None = None, now_ms: int | None = None) -> dict:
    """Log a new paper position of `amount` dollars at the live price. Returns the record."""
    symbol = str(symbol).strip().upper()
    if not SYMBOL.match(symbol):
        raise TradeError(f"bad symbol {symbol!r}: use a ticker like NVDA or a pair like BTCUSDT")
    side = str(side).strip().lower()
    if side not in ("long", "short"):
        raise TradeError("side must be long or short")
    amount = _number(amount, "amount")
    if amount is None or amount > MAX_NOTIONAL:
        raise TradeError(f"amount must be between 0 and {MAX_NOTIONAL:,}")
    stop, target = _number(stop, "stop"), _number(target, "target")
    note = str(note or "").strip()[:500]
    quote = (price_of or live_price)(symbol)
    price = quote["price"]
    if stop is not None and ((side == "long" and stop >= price) or (side == "short" and stop <= price)):
        raise TradeError(f"a {side} stop must be {'below' if side == 'long' else 'above'} the price ({price:,.6g})")
    if target is not None and ((side == "long" and target <= price) or (side == "short" and target >= price)):
        raise TradeError(f"a {side} target must be {'above' if side == 'long' else 'below'} the price ({price:,.6g})")
    fee = amount * FEE_BPS[asset_class(symbol)] / 10_000
    record = {"type": "open", "id": uuid.uuid4().hex[:10], "time": now_ms or int(time.time() * 1000),
              "symbol": symbol, "asset_class": asset_class(symbol), "side": side, "amount": amount,
              "quantity": amount / price, "price": price, "price_time": quote["time"], "source": quote["source"],
              "fee": fee, "stop": stop, "target": target, "note": note}
    with _lock:
        _append(path, record)
    return record


def close_trade(path: str | os.PathLike, trade_id: str, *, note: str = "",
                price_of: Callable[[str], dict] | None = None, now_ms: int | None = None) -> dict:
    """Close an open position at the live price. Returns the close record (with its P&L)."""
    with _lock:
        records = read(path)
        opened = next((r for r in records if r.get("type") == "open" and r["id"] == trade_id), None)
        if opened is None:
            raise TradeError(f"no trade {trade_id!r}")
        if any(r.get("type") == "close" and r["id"] == trade_id for r in records):
            raise TradeError(f"trade {trade_id} is already closed")
        quote = (price_of or live_price)(opened["symbol"])
        exit_price = quote["price"]
        move = exit_price - opened["price"] if opened["side"] == "long" else opened["price"] - exit_price
        value = opened["quantity"] * exit_price
        fee = value * FEE_BPS[opened["asset_class"]] / 10_000
        record = {"type": "close", "id": trade_id, "time": now_ms or int(time.time() * 1000), "price": exit_price,
                  "price_time": quote["time"], "source": quote["source"], "fee": fee,
                  "pnl": opened["quantity"] * move - opened["fee"] - fee, "note": str(note or "").strip()[:500]}
        _append(path, record)
    return record


def book(path: str | os.PathLike, *, price_of: Callable[[str], dict] | None = None) -> dict:
    """Every trade with its status and P&L: open ones marked to the live price."""
    records = read(path)
    closes = {r["id"]: r for r in records if r.get("type") == "close"}
    marks: dict[str, dict | str] = {}
    many = getattr(price_of, "many", None)
    if many is not None:  # fetch every open symbol at once (one Tiingo request for all the stocks)
        wanted = {r["symbol"] for r in records if r.get("type") == "open" and r["id"] not in closes}
        try:
            marks.update(many(sorted(wanted)))
        except Exception:
            pass  # fall back to one by one below
    trades = []
    for r in records:
        if r.get("type") != "open":
            continue
        t = dict(r)
        sign = 1 if t["side"] == "long" else -1
        if t["id"] in closes:
            c = closes[t["id"]]
            t.update(status="closed", exit_price=c["price"], closed=c["time"], pnl=c["pnl"],
                     close_note=c.get("note", ""), result=c["pnl"] / t["amount"])
        else:
            if t["symbol"] not in marks:
                try:
                    marks[t["symbol"]] = (price_of or live_price)(t["symbol"])
                except Exception as e:  # show the trade even when its price can't be fetched
                    marks[t["symbol"]] = f"{type(e).__name__}"
            mark = marks[t["symbol"]]
            if isinstance(mark, dict):
                p = mark["price"]
                pnl = t["quantity"] * (p - t["price"]) * sign - t["fee"]
                hit = None
                if t.get("stop") is not None and ((p <= t["stop"]) if sign > 0 else (p >= t["stop"])):
                    hit = "stop"
                elif t.get("target") is not None and ((p >= t["target"]) if sign > 0 else (p <= t["target"])):
                    hit = "target"
                t.update(status="open", mark=p, mark_time=mark["time"], pnl=pnl, result=pnl / t["amount"], hit=hit)
            else:
                t.update(status="open", mark=None, pnl=None, result=None, hit=None, mark_error=mark)
        trades.append(t)
    closed = [t for t in trades if t["status"] == "closed"]
    open_ = [t for t in trades if t["status"] == "open"]
    return {
        "updated": int(time.time() * 1000),
        "trades": sorted(trades, key=lambda t: -t["time"]),
        "summary": {
            "open": len(open_), "closed": len(closed),
            "open_pnl": sum(t["pnl"] for t in open_ if t["pnl"] is not None),
            "realized_pnl": sum(t["pnl"] for t in closed),
            "wins": sum(1 for t in closed if t["pnl"] > 0),
            "exposure": sum(t["amount"] for t in open_),
        },
        "fee_bps": FEE_BPS,
    }
