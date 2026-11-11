"""Polymarket's crypto price markets: read-only data access and question parsing. No account needed.

Three kinds of market resolve on Binance prices, the same data this sandbox uses:
  above   "Will the price of Bitcoin be above $78,000 on November 11?" - the Binance 1-minute
          candle closing at 12:00 ET that day must close above the strike.
  hit     "Will Bitcoin reach $75,000 on November 10?" / "dip to $71,000" - any Binance 1-minute
          high (low) during that ET day must touch the strike. Also "by December 31, 2026" or
          "in November" versions, over a longer window.
Everything else (5/15-minute "Up or Down", all-time-high, IPO markets, ...) is ignored.
"""
from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

import requests

GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"
USER_AGENT = "trading-sandbox (paper trading research)"
ET = ZoneInfo("America/New_York")
COINS = {"bitcoin": "BTCUSDT", "ethereum": "ETHUSDT", "solana": "SOLUSDT", "xrp": "XRPUSDT"}
FEE_RATE = 0.07  # Polymarket's taker fee rate for crypto markets: fee = shares x rate x p x (1 - p)

_ABOVE = re.compile(r"^Will the price of (Bitcoin|Ethereum|Solana|XRP) be above \$([\d,]+(?:\.\d+)?)(k?) on "
                    r"([A-Z][a-z]+ \d{1,2})\??$", re.I)
_HIT = re.compile(r"^Will (Bitcoin|Ethereum|Solana|XRP) (reach|dip to) \$([\d,]+(?:\.\d+)?)(k?) "
                  r"(on|by|in) (.+?)\??$", re.I)


@dataclass(frozen=True)
class PriceMarket:
    id: str
    question: str
    symbol: str          # Binance symbol it resolves on, e.g. BTCUSDT
    kind: str            # "above" or "hit"
    direction: str       # "up" (above / reach) or "down" (dip to)
    strike: float
    window_start: int    # ms: when the price starts to count (hit) or the market opened (above)
    window_end: int      # ms: resolution time
    yes_token: str
    no_token: str
    closed: bool
    outcome: int | None  # 1 = YES won, 0 = NO won, None = not resolved yet
    yes_price: float | None  # last traded / mid price of YES, 0-1
    best_bid: float | None
    best_ask: float | None
    volume_24h: float

    def to_dict(self) -> dict:
        return asdict(self)


def fee_per_share(price: float, rate: float = FEE_RATE) -> float:
    """Polymarket's taker fee per share bought at `price` (makers pay none)."""
    return rate * price * (1 - price)


def _ms(text: str | None) -> int | None:
    if not text:
        return None
    try:
        return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return None


def _num(x: Any) -> float | None:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def parse_market(m: dict, event: dict | None = None) -> PriceMarket | None:
    """A PriceMarket from a Gamma API market object, or None if it isn't a supported price market."""
    q = (m.get("question") or "").strip()
    end = _ms(m.get("endDate")) or _ms((event or {}).get("endDate"))
    start = _ms((event or {}).get("startDate")) or _ms(m.get("startDate"))
    try:
        tokens = json.loads(m.get("clobTokenIds") or "[]")
        outcomes = [o.lower() for o in json.loads(m.get("outcomes") or "[]")]
        prices = [float(p) for p in json.loads(m.get("outcomePrices") or "[]")]
    except (ValueError, TypeError):
        return None
    if len(tokens) != 2 or outcomes[:2] != ["yes", "no"] or end is None:
        return None
    if (a := _ABOVE.match(q)):
        coin, strike, k, kind, direction = a.group(1), a.group(2), a.group(3), "above", "up"
        window_start = start or end - 7 * 86_400_000
    elif (h := _HIT.match(q)):
        coin, verb, strike, k, prep = h.group(1), h.group(2).lower(), h.group(3), h.group(4), h.group(5).lower()
        kind, direction = "hit", "up" if verb == "reach" else "down"
        if prep == "on":  # that ET day
            window_start = end - 86_400_000
        else:  # "by <date>" / "in <month>": from when the market opened
            window_start = start or end - 30 * 86_400_000
    else:
        return None
    value = float(strike.replace(",", "")) * (1000 if k else 1)
    closed = bool(m.get("closed"))
    outcome = None
    if closed and len(prices) == 2 and {round(p) for p in prices} == {0, 1} and max(prices) > 0.99:
        outcome = 1 if prices[0] > 0.5 else 0
    return PriceMarket(
        id=str(m.get("id")), question=q, symbol=COINS[coin.lower()], kind=kind, direction=direction, strike=value,
        window_start=window_start, window_end=end, yes_token=str(tokens[0]), no_token=str(tokens[1]),
        closed=closed, outcome=outcome, yes_price=prices[0] if prices else None,
        best_bid=_num(m.get("bestBid")), best_ask=_num(m.get("bestAsk")), volume_24h=_num(m.get("volume24hr")) or 0.0,
    )


def daily_slugs(day: date, coins: Iterable[str] = ("bitcoin", "ethereum")) -> list[str]:
    """Event slugs of the daily markets for `day`, in both namings Polymarket has used:
    bitcoin-above-on-november-11-2026 (newer) and bitcoin-above-on-april-15 (older, no year)."""
    plain = f"{day.strftime('%B').lower()}-{day.day}"
    out = []
    for c in coins:
        for base in (f"{c}-above-on-{plain}", f"what-price-will-{c}-hit-on-{plain}"):
            out += [f"{base}-{day.year}", base]
    return out


def daily_markets(client: "Client", day: date, coins: Iterable[str] = ("bitcoin", "ethereum")) -> list["PriceMarket"]:
    """The daily above and hit markets resolving on `day` (ET). Events from another year that
    share an undated slug are left out."""
    seen: set[str] = set()
    out = []
    for m in client.markets(daily_slugs(day, coins)):
        if m.id not in seen and et_day(m.window_end - 1) == day:
            seen.add(m.id)
            out.append(m)
    return out


class Client:
    """Read-only Polymarket client. Closed events and price histories never change, so they are
    cached on disk under `cache_dir` (if given); open ones are always fetched fresh."""

    def __init__(self, cache_dir: str | Path | None = None, session=None, pause: float = 0.0):
        self.cache = Path(cache_dir) if cache_dir else None
        self._local = threading.local()
        self._session = session
        self.pause = pause

    def _http(self):
        if self._session is not None:
            return self._session
        if not hasattr(self._local, "s"):
            self._local.s = requests.Session()
        return self._local.s

    def _get(self, url: str, params: dict) -> Any:
        for attempt in range(4):
            try:
                r = self._http().get(url, params=params, timeout=30, headers={"User-Agent": USER_AGENT})
                if r.status_code == 429 or r.status_code >= 500:
                    raise requests.HTTPError(f"HTTP {r.status_code}")
                r.raise_for_status()
                if self.pause:
                    time.sleep(self.pause)
                return r.json()
            except (requests.RequestException, ValueError):
                if attempt == 3:
                    raise
                time.sleep(1.5 * 2 ** attempt)

    def _cached(self, kind: str, key: str) -> Any:
        if self.cache is None:
            return None
        path = self.cache / kind / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', key)}.json"
        return json.loads(path.read_text()) if path.exists() else None

    def _store(self, kind: str, key: str, value: Any) -> None:
        if self.cache is None:
            return
        path = self.cache / kind / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', key)}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value))

    def event(self, slug: str) -> dict | None:
        """An event by slug (None if there is none), cached once it has closed."""
        cached = self._cached("events", slug)
        if cached is not None:
            return cached or None
        found = self._get(f"{GAMMA}/events", {"slug": slug})
        event = found[0] if found else None
        if event is not None and event.get("closed"):
            self._store("events", slug, event)
        elif event is None and self.cache is not None:
            pass  # might be created later: don't cache a miss
        return event

    def markets(self, slugs: Iterable[str]) -> list[PriceMarket]:
        out = []
        for slug in slugs:
            event = self.event(slug)
            for m in (event or {}).get("markets") or []:
                pm = parse_market(m, event)
                if pm is not None:
                    out.append(pm)
        return out

    def active_price_markets(self, pages: int = 5) -> list[PriceMarket]:
        """Open price markets among the most traded active ones (daily, weekly and longer)."""
        out, seen = [], set()
        for page in range(pages):
            ms = self._get(f"{GAMMA}/markets", {"active": "true", "closed": "false", "limit": 100,
                                                  "offset": page * 100, "order": "volume24hr", "ascending": "false"})
            if not ms:
                break
            for m in ms:
                event = (m.get("events") or [None])[0]
                pm = parse_market(m, event)
                if pm is not None and pm.id not in seen:
                    seen.add(pm.id)
                    out.append(pm)
        return out

    def history(self, token: str, closed: bool, start: int, end: int) -> list[tuple[int, float]]:
        """(time ms, YES price) points every 10 minutes between `start` and `end` (ms), oldest first;
        cached for closed markets. (The API's "max" interval returns nothing for many markets, so
        the range is always given explicitly.)"""
        cached = self._cached("history", token) if closed else None
        if cached is None:
            data = self._get(f"{CLOB}/prices-history", {"market": token, "startTs": start // 1000,
                                                        "endTs": end // 1000, "fidelity": 10})
            cached = [[int(p["t"]) * 1000, float(p["p"])] for p in data.get("history") or []]
            if closed:
                self._store("history", token, cached)
        return [(t, p) for t, p in cached]


def et_day(ms: int) -> date:
    return datetime.fromtimestamp(ms / 1000, tz=ET).date()


def days_between(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def utc(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
