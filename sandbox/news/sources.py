"""Free news and market sources for the research agent. No API keys.

Every fetcher takes a requests-like `session` and returns plain data. `collect` runs them all;
a source that fails is recorded in `errors` and the rest carry on, so one site being down never
stops a research run. Everything fetched is treated as data: it is shown to the analyst model
as quoted material, never as instructions.
"""
from __future__ import annotations

import html
import json
import re
import time
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Mapping, Sequence

import requests

USER_AGENT = "Mozilla/5.0 (trading-sandbox research; +local paper trading)"
MAX_BYTES = 3_000_000  # ignore oversized replies
TIMEOUT = 20

RSS_FEEDS = {
    "CoinDesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "Cointelegraph": "https://cointelegraph.com/rss",
    "The Block": "https://www.theblock.co/rss.xml",
    "Decrypt": "https://decrypt.co/feed",
    "Bitcoin Magazine": "https://bitcoinmagazine.com/feed",
}
GOOGLE_NEWS = "https://news.google.com/rss/search"
BINANCE_SPOT = "https://data-api.binance.vision/api/v3"
BINANCE_FUTURES = "https://fapi.binance.com"
BINANCE_CMS = "https://www.binance.com/bapi/composite/v1/public/cms/article/list/query"
LISTING_CATALOGS = {48: "listing", 161: "delisting"}
FEAR_GREED = "https://api.alternative.me/fng/"
COINGECKO_TRENDING = "https://api.coingecko.com/api/v3/search/trending"
STABLECOINS = "https://stablecoins.llama.fi/stablecoins"
HYPERLIQUID = "https://api.hyperliquid.xyz/info"
POLYMARKET = "https://gamma-api.polymarket.com/markets"
_CRYPTO_WORDS = re.compile(r"\b(bitcoin|btc|ethereum|eth|solana|xrp|crypto|stablecoin|hyperliquid|hype|etf|"
                           r"coinbase|binance|microstrategy|saylor|fed|interest rate|tariff|recession)\b", re.I)

_TAG = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")


def clean(text: str | None, limit: int = 240) -> str:
    """Plain text from feed HTML: tags stripped, entities decoded, whitespace collapsed, truncated."""
    text = _SPACE.sub(" ", html.unescape(_TAG.sub(" ", text or ""))).strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _get(session, url: str, **kw) -> requests.Response:
    r = session.get(url, timeout=TIMEOUT, headers={"User-Agent": USER_AGENT}, **kw)
    r.raise_for_status()
    if len(r.content) > MAX_BYTES:
        raise ValueError(f"reply too large ({len(r.content)} bytes)")
    return r


def _published_ms(text: str | None) -> int | None:
    if not text:
        return None
    try:
        return int(parsedate_to_datetime(text).timestamp() * 1000)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None


def parse_rss(xml_text: str | bytes, source: str) -> list[dict]:
    """Items of an RSS 2.0 feed as {source, title, link, published (ms or None), summary}."""
    root = ET.fromstring(xml_text)
    items = []
    for item in root.iter("item"):
        title = clean(item.findtext("title"), 200)
        if not title:
            continue
        items.append({
            "source": source,
            "title": title,
            "link": (item.findtext("link") or "").strip(),
            "published": _published_ms(item.findtext("pubDate")),
            "summary": clean(item.findtext("description"), 240),
        })
    return items


def fetch_feed(session, source: str, url: str) -> list[dict]:
    return parse_rss(_get(session, url).content, source)


def fetch_google_news(session, query: str) -> list[dict]:
    """Recent Google News results for a search, e.g. "Hyperliquid" or "bitcoin ETF"."""
    r = _get(session, GOOGLE_NEWS, params={"q": f"{query} when:2d", "hl": "en-US", "gl": "US", "ceid": "US:en"})
    items = parse_rss(r.content, f"Google News: {query}")
    for item in items:
        item["summary"] = ""  # Google's descriptions only repeat the title as links
    return items


def fetch_binance_announcements(session, per_catalog: int = 10) -> list[dict]:
    """Recent Binance listing and delisting announcements as {kind, title, published}."""
    out = []
    for catalog, kind in LISTING_CATALOGS.items():
        r = _get(session, BINANCE_CMS, params={"type": 1, "catalogId": catalog, "pageNo": 1, "pageSize": per_catalog})
        for c in (r.json().get("data") or {}).get("catalogs") or []:
            for a in c.get("articles") or []:
                out.append({"kind": kind, "title": clean(a.get("title"), 200), "published": a.get("releaseDate")})
    return out


def fetch_fear_greed(session) -> dict:
    data = _get(session, FEAR_GREED, params={"limit": 8}).json()["data"]
    return {"value": int(data[0]["value"]), "label": data[0]["value_classification"],
            "week_ago": int(data[7]["value"]) if len(data) > 7 else None}


def fetch_trending(session, limit: int = 10) -> list[str]:
    coins = _get(session, COINGECKO_TRENDING).json().get("coins") or []
    out = []
    for c in coins[:limit]:
        item = c.get("item") or {}
        rank = item.get("market_cap_rank")
        out.append(f"{item.get('name')} ({item.get('symbol')}, rank {rank if rank else 'n/a'})")
    return out


def fetch_stablecoins(session) -> dict:
    """Total USD stablecoin supply and its change: new stablecoins are dry powder entering crypto."""
    assets = _get(session, STABLECOINS, params={"includePrices": "false"}).json()["peggedAssets"]

    def total(key: str) -> float:
        return sum(float((a.get(key) or {}).get("peggedUSD") or 0) for a in assets if a.get("pegType") == "peggedUSD")

    now, day, week = total("circulating"), total("circulatingPrevDay"), total("circulatingPrevWeek")
    return {"total_usd_bn": round(now / 1e9, 1), "change_1d_pct": _pct(now, day), "change_7d_pct": _pct(now, week)}


def fetch_stock_market(symbols: Sequence[str], now_ms: int, fetch_daily=None, quotes=None) -> dict[str, dict]:
    """Per US stock/ETF ticker: the live price (Tiingo IEX, one request for all of them) and the
    last close with its 1-, 7- and 30-day change (Tiingo daily bars, one request per ticker).

    `price` is the live price, so predictions are recorded at what the stock trades at now, not
    at a close that may be a day old. If the live quote fails, `price` is None (the prediction gets
    no entry price rather than a stale one). Tickers without daily data are left out."""
    if fetch_daily is None:
        from sandbox.data import fetch_daily
    if quotes is None:
        from sandbox.manual.trades import live_prices as quotes
    try:
        live = quotes(list(symbols))
    except Exception:
        live = {}
    out: dict[str, dict] = {}
    for symbol in symbols:
        bars = fetch_daily(symbol, now_ms - 50 * 86_400_000, now_ms, now_ms=now_ms)
        closes = [b.close for b in bars]
        if len(closes) < 2:
            continue
        now_price = (live.get(symbol) or {}).get("price")
        out[symbol] = {"price": now_price, "last_close": closes[-1],
                       "since_close_pct": _pct(now_price, closes[-1]) if now_price else None,
                       "change_24h_pct": _pct(closes[-1], closes[-2]),
                       "change_7d_pct": _pct(closes[-1], closes[-6]) if len(closes) >= 6 else None,
                       "change_30d_pct": _pct(closes[-1], closes[-22]) if len(closes) >= 22 else None,
                       "stock": True}
    return out


def fetch_market(session, symbols: Sequence[str]) -> dict[str, dict]:
    """Per Binance USDT symbol: price, 24h/7d/30d change, funding (yearly) and 7-day open interest change."""
    out: dict[str, dict] = {}
    for symbol in symbols:
        row: dict[str, Any] = {}
        k = _get(session, f"{BINANCE_SPOT}/klines", params={"symbol": symbol, "interval": "1d", "limit": 31}).json()
        closes = [float(x[4]) for x in k]
        if not closes:
            continue
        ticker = _get(session, f"{BINANCE_SPOT}/ticker/24hr", params={"symbol": symbol}).json()
        row["price"] = float(ticker["lastPrice"])
        row["change_24h_pct"] = round(float(ticker["priceChangePercent"]), 2)
        row["change_7d_pct"] = _pct(closes[-1], closes[-8]) if len(closes) >= 8 else None
        row["change_30d_pct"] = _pct(closes[-1], closes[0]) if len(closes) >= 31 else None
        try:
            f = _get(session, f"{BINANCE_FUTURES}/fapi/v1/fundingRate", params={"symbol": symbol, "limit": 9}).json()
            row["funding_apr_pct"] = round(sum(float(x["fundingRate"]) for x in f) * 365 / 3 * 100, 1) if f else None
            oi = _get(session, f"{BINANCE_FUTURES}/futures/data/openInterestHist",
                      params={"symbol": symbol, "period": "1d", "limit": 8}).json()
            if isinstance(oi, list) and len(oi) >= 2:
                row["open_interest_7d_pct"] = _pct(float(oi[-1]["sumOpenInterestValue"]),
                                                   float(oi[0]["sumOpenInterestValue"]))
        except (requests.RequestException, ValueError, KeyError):
            row["funding_apr_pct"] = None  # no perpetual market (or the futures API is down)
        out[symbol] = row
    return out


def fetch_hyperliquid(session, coins: Sequence[str] = ("HYPE",), top: int = 8) -> dict:
    """Hyperliquid perpetuals: the named coins, plus the most traded markets (incl. pre-launch ones)."""
    r = session.post(HYPERLIQUID, json={"type": "metaAndAssetCtxs"}, timeout=TIMEOUT,
                     headers={"User-Agent": USER_AGENT})
    r.raise_for_status()
    meta, ctxs = r.json()
    rows = []
    for asset, ctx in zip(meta["universe"], ctxs):
        if asset.get("isDelisted"):
            continue
        mark, prev = float(ctx.get("markPx") or 0), float(ctx.get("prevDayPx") or 0)
        rows.append({
            "name": asset["name"], "price": mark,
            "change_24h_pct": _pct(mark, prev) if prev else None,
            "funding_apr_pct": round(float(ctx.get("funding") or 0) * 24 * 365 * 100, 1),  # hourly funding
            "volume_24h_usd_m": round(float(ctx.get("dayNtlVlm") or 0) / 1e6, 1),
        })
    named = [r for r in rows if r["name"] in coins]
    busiest = sorted((r for r in rows if r["name"] not in coins), key=lambda r: -r["volume_24h_usd_m"])[:top]
    return {"named": named, "most_traded": busiest}


def fetch_polymarket(session, limit: int = 12) -> list[dict]:
    """The most traded open Polymarket markets about crypto (or the macro news that moves it),
    as the crowd's probabilities: {question, yes_pct, volume_24h_usd_k, ends}. Skips the
    5/15-minute "Up or Down" games, which carry no information."""
    r = _get(session, POLYMARKET, params={"active": "true", "closed": "false", "limit": 100,
                                          "order": "volume24hr", "ascending": "false"})
    out = []
    for m in r.json():
        q = clean(m.get("question"), 160)
        if not q or "Up or Down" in q or not _CRYPTO_WORDS.search(q):
            continue
        try:
            yes = float(json.loads(m.get("outcomePrices") or "[]")[0])
        except (ValueError, IndexError, TypeError):
            continue
        if not 0.02 <= yes <= 0.98:
            continue  # already decided: no information
        out.append({"question": q, "yes_pct": round(yes * 100, 1),
                    "volume_24h_usd_k": round(float(m.get("volume24hr") or 0) / 1000), "ends": (m.get("endDate") or "")[:10]})
        if len(out) >= limit:
            break
    return out


def collect(
    session=None,
    *,
    symbols: Sequence[str],
    queries: Sequence[str] = (),
    stocks: Sequence[str] = (),
    stock_queries: Sequence[str] = (),
    feeds: Mapping[str, str] = RSS_FEEDS,
    hours: float = 24,
    now_ms: int | None = None,
    log: Callable[[str], None] = lambda line: None,
) -> dict:
    """Everything the analyst reads, from every source; failures go to `errors`.

    Headlines older than `hours` are dropped and duplicates (same title) removed, newest first.
    """
    session = session or requests.Session()
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    snap: dict[str, Any] = {"time": now_ms, "headlines": [], "errors": {}, "counts": {}}

    def attempt(name: str, fn: Callable[[], Any]) -> Any:
        try:
            value = fn()
            snap["counts"][name] = len(value) if isinstance(value, (list, dict)) else 1
            return value
        except Exception as e:  # any one source failing must not stop the run
            snap["errors"][name] = f"{type(e).__name__}: {clean(str(e), 160)}"
            log(f"research: {name} failed ({snap['errors'][name]})")
            return None

    for name, url in feeds.items():
        snap["headlines"] += attempt(name, lambda u=url, n=name: fetch_feed(session, n, u)) or []
    for q in queries:
        snap["headlines"] += attempt(f"Google News: {q}", lambda q=q: fetch_google_news(session, q)) or []
    for q in stock_queries:  # tagged, so the briefing can keep room for them among the crypto news
        found = attempt(f"Google News: {q}", lambda q=q: fetch_google_news(session, q)) or []
        snap["headlines"] += [{**h, "topic": "stocks"} for h in found]
    cutoff = now_ms - hours * 3_600_000
    seen: set[str] = set()
    fresh = []
    for h in sorted(snap["headlines"], key=lambda h: -(h["published"] or 0)):
        key = h["title"].lower()
        if key in seen or (h["published"] is not None and not cutoff <= h["published"] <= now_ms + 3_600_000):
            continue
        seen.add(key)
        fresh.append(h)
    snap["headlines"] = fresh
    snap["announcements"] = attempt("Binance announcements", lambda: fetch_binance_announcements(session)) or []
    snap["fear_greed"] = attempt("Fear & Greed", lambda: fetch_fear_greed(session))
    snap["trending"] = attempt("CoinGecko trending", lambda: fetch_trending(session)) or []
    snap["stablecoins"] = attempt("Stablecoins", lambda: fetch_stablecoins(session))
    snap["market"] = attempt("Binance market", lambda: fetch_market(session, symbols)) or {}
    if stocks:
        snap["market"].update(attempt("Tiingo stocks", lambda: fetch_stock_market(stocks, now_ms)) or {})
    snap["hyperliquid"] = attempt("Hyperliquid", lambda: fetch_hyperliquid(session))
    snap["polymarket"] = attempt("Polymarket", lambda: fetch_polymarket(session)) or []
    return snap


def _pct(now: float, then: float) -> float | None:
    return round((now / then - 1) * 100, 2) if then else None
