"""The paper betting book: scan open markets, place paper bets at the real asks, settle them.

Everything is fake money. Bets are appended to a ledger (data/polymarket/bets.jsonl) and never
edited; settlements are appended as separate lines, using the outcome Polymarket paid.

Unlike the backtest, which only knows each market's traded price, bets here pay the live order
book's best ask (YES) or 1 - best bid (NO), plus Polymarket's taker fee: so the paper results
show whether the model's edge survives real prices.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Sequence

import requests

from sandbox.polymarket.backtest import bet
from sandbox.polymarket.markets import GAMMA, ET, Client, PriceMarket, daily_markets, fee_per_share, parse_market
from sandbox.polymarket.model import brier, market_probability, realized_vol

BINANCE_SPOT = "https://data-api.binance.vision/api/v3"
H = 3_600_000
DEFAULT_LEDGER = "data/polymarket/bets.jsonl"
DEFAULT_SCORECARD = "results/polymarket-scorecard.json"


def binance_hourly(symbol: str, hours: int, session=None) -> list[list]:
    """The last `hours` closed hourly bars: [open_time, open, high, low, close, ...]."""
    session = session or requests
    r = session.get(f"{BINANCE_SPOT}/klines", params={"symbol": symbol, "interval": "1h", "limit": min(1000, hours + 1)},
                    timeout=20)
    r.raise_for_status()
    now = int(time.time() * 1000)
    return [k for k in r.json() if k[0] + H <= now]


def scan(client: Client, *, kinds: Sequence[str] = ("hit",), coins: Sequence[str] = ("bitcoin", "ethereum"),
         vol_days: float = 7, vol_mult: float = 1.0, min_edge: float = 0.05, stake: float = 100.0,
         now_ms: int | None = None, hourly: Callable[[str, int], list] = binance_hourly) -> list[dict]:
    """Every open price market of `kinds`, with the model's probability, the real prices and any bet."""
    now = now_ms if now_ms is not None else int(time.time() * 1000)
    today = datetime.fromtimestamp(now / 1000, tz=ET).date()
    found: dict[str, PriceMarket] = {}
    for day in (today, today + timedelta(days=1)):
        for m in daily_markets(client, day, coins):
            found[m.id] = m
    for m in client.active_price_markets(pages=3):
        found.setdefault(m.id, m)
    bars: dict[str, list] = {}
    rows = []
    for m in found.values():
        if m.closed or m.kind not in kinds or m.window_end <= now or m.window_start > now:
            continue
        if m.symbol not in bars:
            bars[m.symbol] = hourly(m.symbol, int(max(vol_days * 24, (now - m.window_start) / H)) + 2)
        b = bars[m.symbol]
        if len(b) < vol_days * 24:
            continue
        closes = [float(k[4]) for k in b]
        spot = closes[-1]
        sigma = realized_vol(closes[-int(vol_days * 24) - 1:], 24 * 365)
        window = [k for k in b if k[0] >= m.window_start]
        touched = m.kind == "hit" and (any(float(k[2]) >= m.strike for k in window) if m.direction == "up"
                                       else any(float(k[3]) <= m.strike for k in window))
        p_model = market_probability(m.kind, m.direction, spot, m.strike, sigma * vol_mult, m.window_end - now, touched)
        if m.best_ask is None or m.best_bid is None:
            continue  # no live book: nothing could really be bought
        p_market = (m.best_bid + m.best_ask) / 2
        offer = bet(p_model, p_market, half_spread=0.0, min_edge=min_edge, stake=stake,
                    yes_price=m.best_ask, no_price=1 - m.best_bid)
        if offer is not None:
            offer["why"] = explain_bet(m, spot, sigma * vol_mult, (m.window_end - now) / H, touched, p_model,
                                       m.best_bid, m.best_ask, offer)
        rows.append({"market": m.to_dict(), "time": now, "spot": spot, "sigma": sigma * vol_mult,
                     "p_model": p_model, "p_market": p_market, "bet": offer})
    return sorted(rows, key=lambda r: -(r["bet"]["expected_return"] if r["bet"] else -1))


def explain_bet(m: PriceMarket, spot: float, sigma: float, hours_left: float, touched: bool, p_model: float,
                bid: float, ask: float, offer: dict) -> str:
    """Why a paper bet is placed, in words with its numbers."""
    coin = m.symbol.removesuffix("USDT")
    if m.kind == "hit":
        event = f"{coin} {'reaching' if m.direction == 'up' else 'dipping to'} ${m.strike:,.6g}"
    else:
        event = f"{coin} closing above ${m.strike:,.6g}"
    distance = m.strike / spot - 1
    fee = fee_per_share(offer["price"])
    return (f"Model: {coin} is at ${spot:,.6g} ({distance:+.1%} to the strike) with {sigma:.0%} yearly volatility and "
            f"{hours_left:.1f} hours left, so the chance of {event} is {p_model:.1%}"
            + (" (already touched)" if touched else "") +
            f". The market prices it at {(bid + ask) / 2:.1%} (bid {bid:.3f} / ask {ask:.3f}). Buying "
            f"{offer['side'].upper()} at {offer['price']:.3f} plus a {fee:.4f} fee per share: expected return "
            f"{offer['expected_return']:+.0%} if the model is right.")


def read_ledger(path: str | os.PathLike) -> list[dict]:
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


def is_daily(m: dict) -> bool:
    """A market resolving within a day of when its price starts to count (what the backtest tested)."""
    return m["window_end"] - m["window_start"] <= 25 * H


def place(rows: Sequence[dict], ledger: str | os.PathLike, *, max_new: int = 10, daily_only: bool = True,
          log=print) -> list[dict]:
    """Append a paper bet for each scanned market with an offer that hasn't been bet on yet.

    With `daily_only` (the default), only daily markets are bet on: the backtest tested the model on
    those, not on month- or year-long ones, which are scanned for information only.
    """
    already = {r["market_id"] for r in read_ledger(ledger) if r.get("type") == "bet"}
    placed = []
    for row in rows:
        b, m = row["bet"], row["market"]
        if b is None or m["id"] in already or len(placed) >= max_new or (daily_only and not is_daily(m)):
            continue
        record = {"type": "bet", "id": uuid.uuid4().hex[:12], "time": row["time"], "market_id": m["id"],
                  "question": m["question"], "symbol": m["symbol"], "kind": m["kind"], "direction": m["direction"],
                  "strike": m["strike"], "resolves": m["window_end"], "side": b["side"], "price": b["price"],
                  "shares": b["shares"], "fee": b["fee"], "stake": b["stake"], "expected_return": b["expected_return"],
                  "p_model": row["p_model"], "p_market": row["p_market"], "spot": row["spot"], "sigma": row["sigma"],
                  "why": b.get("why", "")}
        _append(ledger, record)
        placed.append(record)
        log(f"polymarket: paper bet {b['side'].upper()} @ {b['price']:.3f} on {m['question']} "
            f"(model {row['p_model']:.0%} vs market {row['p_market']:.0%}, expected {b['expected_return']:+.0%})")
    return placed


def settle(client: Client, ledger: str | os.PathLike, *, now_ms: int | None = None, log=print) -> list[dict]:
    """Append a settlement for each bet whose market has resolved."""
    now = now_ms if now_ms is not None else int(time.time() * 1000)
    records = read_ledger(ledger)
    done = {r["bet_id"] for r in records if r.get("type") == "settle"}
    out = []
    for b in records:
        if b.get("type") != "bet" or b["id"] in done or b["resolves"] > now:
            continue
        data = client._get(f"{GAMMA}/markets/{b['market_id']}", {})
        m = parse_market(data, (data.get("events") or [None])[0])
        if m is None or m.outcome is None:
            continue  # resolution not posted yet
        won = (m.outcome == 1) == (b["side"] == "yes")
        payout = b["shares"] if won else 0.0
        record = {"type": "settle", "bet_id": b["id"], "time": now, "outcome": m.outcome, "won": won,
                  "payout": payout, "pnl": payout - b["stake"]}
        _append(ledger, record)
        out.append(record)
        log(f"polymarket: settled {b['question']}: {'won' if won else 'lost'} ${record['pnl']:+.2f}")
    return out


def scorecard(ledger: str | os.PathLike, path: str | os.PathLike, *, scan_rows: Sequence[dict] = (),
              backtest: str | os.PathLike | None = None, now_ms: int | None = None) -> dict:
    """Write the dashboard's summary: paper results, the latest scan and the backtest's headline."""
    records = read_ledger(ledger)
    settles = {r["bet_id"]: r for r in records if r.get("type") == "settle"}
    bets = [{**r, **({"settled": settles[r["id"]]} if r["id"] in settles else {})}
            for r in records if r.get("type") == "bet"]
    done = [b for b in bets if "settled" in b]
    staked = sum(b["stake"] for b in done)
    pnl = sum(b["settled"]["pnl"] for b in done)
    outcomes = [b["settled"]["outcome"] for b in done]
    card = {
        "updated": now_ms if now_ms is not None else int(time.time() * 1000),
        "paper": {
            "bets": len(bets), "open": len(bets) - len(done), "settled": len(done),
            "wins": sum(1 for b in done if b["settled"]["won"]), "staked": staked, "pnl": pnl,
            "roi": pnl / staked if staked else None,
            "brier_model": brier([b["p_model"] for b in done], outcomes),
            "brier_market": brier([b["p_market"] for b in done], outcomes),
        },
        "bets": sorted(bets, key=lambda b: -b["time"])[:300],
        "scan": [{"question": r["market"]["question"], "kind": r["market"]["kind"], "resolves": r["market"]["window_end"],
                  "p_model": r["p_model"], "p_market": r["p_market"], "best_bid": r["market"]["best_bid"],
                  "best_ask": r["market"]["best_ask"], "bet": r["bet"]} for r in scan_rows][:60],
    }
    if backtest and Path(backtest).exists():
        bt = json.loads(Path(backtest).read_text())
        card["backtest"] = {"start": bt["start"], "end": bt["end"], "markets": bt["markets"], "params": bt["params"],
                            "by_vol_mult": {k: {kk: vv for kk, vv in v.items() if kk != "rows"}
                                            for k, v in bt["by_vol_mult"].items()}}
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(card, allow_nan=False))
    os.replace(tmp, path)
    return card


def utc_text(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
