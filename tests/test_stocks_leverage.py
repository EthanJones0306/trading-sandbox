"""Stocks and ETFs: margin financing, leveraged hold, live stock sessions, analyst stocks, batched quotes.

No network: Tiingo and Binance are faked.
"""
from types import SimpleNamespace

import pytest

from sandbox.agents.leveraged_hold import LeveragedHold
from sandbox.data import CandleStore, parse_date
from sandbox.live import LiveSession, new_config
from sandbox.live.config import LiveConfig, default_llm
from sandbox.live.session import TIINGO_RETRY_MS, next_trading_day
from sandbox.manual import trades as manual
from sandbox.news.sources import fetch_stock_market
from sandbox.replay import Financing, Simulation, run_backtest
from sandbox.research.analyst import briefing
from sandbox.server import cached_prices
from sandbox.types import Candle, Direction

DAY = 86_400_000


def flat(symbol, n, start, price=100.0):
    return [Candle(symbol, start + i * DAY, price, price, price, price, 1.0) for i in range(n)]


# --- margin financing -----------------------------------------------------------------------------

def test_margin_interest_on_borrowed_money():
    """2x on flat prices for a year borrows ~1x equity: ~10% interest on ~$10k."""
    candles = {"SPY": flat("SPY", 366, parse_date("2024-01-01"))}
    paid = run_backtest(candles, [LeveragedHold(2.0)], bars_per_year=365, financing=Financing(0.10, 0.0))
    free = run_backtest(candles, [LeveragedHold(2.0)], bars_per_year=365)
    cost = paid.agents[0].extra["financing_paid"]
    assert 850 < cost < 1050
    assert "financing_paid" not in free.agents[0].extra
    gap = free.agents[0].equity_curve[-1][1] - paid.agents[0].equity_curve[-1][1]
    assert gap == pytest.approx(cost, rel=0.02)


def test_unlevered_long_pays_nothing():
    from sandbox.agents.buy_and_hold import BuyAndHold

    candles = {"SPY": flat("SPY", 60, parse_date("2024-01-01"))}
    r = run_backtest(candles, [BuyAndHold()], bars_per_year=365, financing=Financing(0.10, 0.05))
    assert r.agents[0].extra["financing_paid"] == pytest.approx(0.0, abs=1e-9)


def test_short_borrow_fee_and_margin_formula():
    sim = Simulation.__new__(Simulation)
    sim.financing, sim.financing_paid = Financing(margin_rate=0.06, borrow_rate=0.02), [0.0]
    positions = {1: SimpleNamespace(symbol="A", quantity=30, direction=Direction.LONG),
                 2: SimpleNamespace(symbol="B", quantity=10, direction=Direction.SHORT)}
    account = SimpleNamespace(cash=0.0, positions=positions, equity=lambda closes: 1000.0)
    sim._charge_financing(0, account, {"A": 100.0, "B": 50.0}, 365 * DAY)
    # longs $3,000 vs equity $1,000 -> $2,000 borrowed at 6%; $500 short at 2%
    assert sim.financing_paid[0] == pytest.approx(120 + 10)
    assert account.cash == pytest.approx(-130)


def test_leveraged_hold_validates_leverage():
    for bad in (0, -1, 11, float("nan")):
        with pytest.raises(ValueError):
            LeveragedHold(bad)


# --- live stock sessions -------------------------------------------------------------------------

def test_next_trading_day_skips_weekends():
    fri, mon, tue = parse_date("2026-01-09"), parse_date("2026-01-12"), parse_date("2026-01-13")
    assert next_trading_day(fri) == mon
    assert next_trading_day(mon) == tue
    assert next_trading_day(parse_date("2026-01-10")) == mon  # a Saturday


def test_config_source_round_trip_and_old_configs():
    stock = new_config("s", symbols=["spy"], interval="1d", agents=["buy_and_hold"], now_ms=parse_date("2026-01-07"),
                       source="tiingo")
    assert stock.to_dict()["source"] == "tiingo"
    assert LiveConfig.from_dict(stock.to_dict()) == stock
    crypto = new_config("c", symbols=["BTCUSDT"], interval="1h", agents=["buy_and_hold"], now_ms=parse_date("2026-01-07"))
    assert "source" not in crypto.to_dict()  # configs look exactly as before stock sessions
    assert LiveConfig.from_dict(crypto.to_dict()).source == "binance"
    with pytest.raises(ValueError):
        new_config("s", symbols=["SPY"], interval="1h", agents=["buy_and_hold"], now_ms=0, source="tiingo")


class FakeTiingo:
    """Weekday daily bars of SPY, published once their UTC day is over (and not `hidden`)."""

    def __init__(self, now):
        start = parse_date("2025-10-01")
        self.candles = [c for i, c in enumerate(flat("SPY", 140, start))]
        self.candles = [Candle("SPY", c.open_time, 100 + i, 101 + i, 99 + i, 100.5 + i, 1.0)
                        for i, c in enumerate(self.candles) if __import__("time").gmtime(c.open_time / 1000).tm_wday < 5]
        self.now, self.hidden, self.calls = now, set(), 0

    def __call__(self, symbol, interval, start, end, now_ms=None):
        assert interval == "1d"
        self.calls += 1
        return [c for c in self.candles if start <= c.open_time < end and c.open_time + DAY <= self.now
                and c.open_time not in self.hidden]

    def clock(self):
        return self.now


def test_live_stock_session_trades_daily_bars_and_backs_off(tmp_path):
    wed = parse_date("2026-01-07")
    market = FakeTiingo(wed + 5 * 3_600_000)
    config = new_config("stocks", symbols=["SPY"], interval="1d", agents=["buy_and_hold"], now_ms=market.now,
                        warmup_days=30, llm={**default_llm(), "cache": "none"}, source="tiingo")
    with CandleStore(tmp_path / "market.db") as store:
        s = LiveSession(config, store, results_dir=tmp_path, stock_fetch=market, clock=market.clock,
                        log=lambda line: None)
        assert s.sim.bars_per_year == 252
        assert s.bars_processed == 0 and s.next_bar_due == wed + DAY

        market.now = wed + DAY + 3_600_000  # Thursday 01:00: Wednesday's bar is out
        assert s.poll() == 1

        fri = wed + 2 * DAY
        market.hidden.add(wed + DAY)  # Thursday's bar is late
        market.now = fri + 3_600_000
        assert s.poll() == 0
        assert s.next_bar_due == market.now + TIINGO_RETRY_MS  # wait an hour, not a minute

        market.hidden.clear()
        market.now = fri + DAY + 3_600_000  # Saturday: Thursday's and Friday's bars
        assert s.poll() == 2
        assert s.next_bar_due == fri + 4 * DAY  # Monday's bar, complete at Tuesday 00:00


# --- the analyst on stocks -------------------------------------------------------------------------

def test_fetch_stock_market_changes():
    now = parse_date("2026-03-01")

    def fetch_daily(symbol, start, end, now_ms=None):
        if symbol == "NONE":
            return []
        return [Candle(symbol, start + i * DAY, 0, 0, 0, 100.0 + i, 1.0) for i in range(30)]

    m = fetch_stock_market(["NVDA", "NONE"], now, fetch_daily=fetch_daily,
                           quotes=lambda syms: {"NVDA": {"price": 120.0}})
    assert list(m) == ["NVDA"]
    nvda = m["NVDA"]
    # predictions are recorded at the live price, not the (possibly day-old) close
    assert nvda["price"] == 120 and nvda["last_close"] == 129 and nvda["stock"] is True
    assert nvda["since_close_pct"] == pytest.approx((120 / 129 - 1) * 100, abs=0.01)
    assert nvda["change_24h_pct"] == pytest.approx((129 / 128 - 1) * 100, abs=0.01)
    assert nvda["change_7d_pct"] == pytest.approx((129 / 124 - 1) * 100, abs=0.01)
    assert nvda["change_30d_pct"] == pytest.approx((129 / 108 - 1) * 100, abs=0.01)


def test_failed_live_quote_leaves_no_entry_price():
    def fetch_daily(symbol, start, end, now_ms=None):
        return [Candle(symbol, start + i * DAY, 0, 0, 0, 100.0, 1.0) for i in range(5)]

    def broken(symbols):
        raise RuntimeError("IEX down")

    m = fetch_stock_market(["NVDA"], parse_date("2026-03-01"), fetch_daily=fetch_daily, quotes=broken)
    assert m["NVDA"]["price"] is None and m["NVDA"]["last_close"] == 100


def test_analyst_records_stock_calls_at_live_price():
    from sandbox.research.analyst import analyze

    snap = {"time": parse_date("2026-03-01"), "headlines": [], "market": {
        "NVDA": {"price": 166.19, "last_close": 173.73, "since_close_pct": -4.34, "change_24h_pct": 1.0,
                 "stock": True}}}
    reply = {"market_view": "x", "regime": "neutral", "watchlist": [], "predictions": [
        {"asset": "NVDA", "direction": "short", "conviction": 8, "horizon_days": 14, "catalyst": "c",
         "invalidation": "i"}]}
    caller = SimpleNamespace(provider="fake", issues=[],
                             ask=lambda *a: {"text": __import__("json").dumps(reply), "model": "m"})
    entry = analyze(snap, caller, tradable=["NVDA"])
    assert entry["predictions"][0]["price"] == 166.19


def test_briefing_lists_stocks_as_stocks():
    snap = {"time": parse_date("2026-03-01"), "headlines": [], "market": {
        "BTCUSDT": {"price": 70000, "change_24h_pct": 1.0},
        "NVDA": {"price": 164.6, "last_close": 170.0, "since_close_pct": -3.18, "change_24h_pct": -3.0,
                 "change_7d_pct": None, "change_30d_pct": 5.0, "stock": True},
        "SPY": {"price": None, "last_close": 700.0, "change_24h_pct": 0.5, "stock": True}}}
    text = briefing(snap, tradable=["BTCUSDT", "NVDA", "SPY"])
    assert "Tradable assets: BTC, NVDA, SPY" in text
    assert ("- NVDA (US stock/ETF): $164.6 now, -3.2% since the last close | last close $170: "
            "1d -3.0%, 7d n/a, 30d +5.0%") in text
    assert "- SPY (US stock/ETF): live price n/a | last close $700" in text
    assert "- BTC: $70,000" in text


def test_briefing_with_stocks_and_everything_else():
    """Regression: the stock lines once clobbered the briefing's clock, crashing on headlines."""
    now = parse_date("2026-03-01")
    snap = {"time": now, "market": {"NVDA": {"price": 164.6, "last_close": 170.0, "stock": True}},
            "headlines": [{"title": "Nvidia falls", "source": "X", "published": now - 3_600_000, "summary": "s"}],
            "announcements": [{"kind": "listing", "title": "New coin", "published": now - DAY}]}
    opened = [{"asset": "NVDA", "direction": "short", "conviction": 8, "horizon_days": 14, "made": now - DAY,
               "price": 170.0, "catalyst": "c"}]
    text = briefing(snap, tradable=["NVDA"], open_predictions=opened)
    assert "[1h ago, X] Nvidia falls" in text and "listing: New coin" in text
    assert "short NVDA conviction 8, 1.0 of 14 days, price since -3.2%" in text


# --- quotes for Ethan's trades: one Tiingo request for all stocks, cached longer ------------------------

class FakeHTTP:
    def __init__(self):
        self.urls = []

    def get(self, url, params=None, timeout=None):
        self.urls.append((url, dict(params or {})))
        if "tiingo" in url:
            rows = [{"ticker": t.lower(), "last": 10.0 + i} for i, t in enumerate(params["tickers"].split(","))]
        else:
            rows = {"price": "70000"}
        return SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: rows)


def test_live_prices_batches_stocks(monkeypatch):
    monkeypatch.setenv("TIINGO_API_KEY", "test-key")
    http = FakeHTTP()
    q = manual.live_prices(["SPY", "NVDA", "BTCUSDT"], http)
    assert q["NVDA"]["price"] == 10.0 and q["SPY"]["price"] == 11.0 and q["BTCUSDT"]["price"] == 70000
    tiingo = [p for u, p in http.urls if "tiingo" in u]
    assert len(tiingo) == 1 and tiingo[0]["tickers"] == "NVDA,SPY"


def test_cached_prices_keeps_stocks_longer(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr("sandbox.server.time.time", lambda: clock[0])
    calls = []

    def many(symbols):
        calls.append(tuple(symbols))
        return {s: {"price": 1.0} for s in symbols}

    get = cached_prices(lambda s: {"price": 2.0}, ttl=30, many=many)
    get.many(["SPY", "BTCUSDT"])
    clock[0] += 60  # crypto stale, stock still fresh (10 x 30s)
    get.many(["SPY", "BTCUSDT"])
    clock[0] += 300
    get.many(["SPY", "BTCUSDT"])
    assert calls == [("SPY", "BTCUSDT"), ("BTCUSDT",), ("SPY", "BTCUSDT")]


def test_book_uses_batch_quotes(tmp_path):
    ledger = tmp_path / "trades.jsonl"
    seen = []

    def one(symbol):
        seen.append(symbol)
        return {"price": 100.0, "time": 0, "source": "test"}

    for sym in ("NVDA", "SPY"):
        manual.open_trade(ledger, symbol=sym, side="short" if sym == "NVDA" else "long", amount=1000, price_of=one)
    seen.clear()
    batches = []

    def price_of(symbol):
        raise AssertionError("should use the batch")

    price_of.many = lambda syms: batches.append(syms) or {s: {"price": 90.0, "time": 0, "source": "t"} for s in syms}
    book = manual.book(ledger, price_of=price_of)
    assert batches == [["NVDA", "SPY"]]
    assert book


def test_stock_news_is_searched_and_keeps_room_in_the_briefing():
    from sandbox.research.analyst import pick_headlines
    from sandbox.research.commands import stock_queries

    assert stock_queries([]) == []
    assert stock_queries(["SPY", "NVDA", "XYZ"]) == ["stock market today", "Federal Reserve interest rates",
                                                    "Nvidia stock", "XYZ stock"]
    crypto = [{"title": f"c{i}", "published": 1000 - i} for i in range(100)]  # newer than every stock headline
    stocks = [{"title": f"s{i}", "published": 500 - i, "topic": "stocks"} for i in range(40)]
    picked = pick_headlines(crypto + stocks, 45)
    assert len(picked) == 45 and sum(h.get("topic") == "stocks" for h in picked) == 15
    assert [h["published"] for h in picked] == sorted((h["published"] for h in picked), reverse=True)
    assert len(pick_headlines(crypto, 45)) == 45  # no stock news: all crypto
    assert sum(h.get("topic") == "stocks" for h in pick_headlines(crypto[:10] + stocks, 45)) == 35  # spare room is used
