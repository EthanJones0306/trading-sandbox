"""Polymarket: market parsing, the volatility model, the backtest and the paper book. Fake clients and
synthetic prices only; nothing here touches the network."""
import json
import math
from datetime import date

import pytest

from sandbox.polymarket import backtest as bt
from sandbox.polymarket import book
from sandbox.polymarket.markets import Client, daily_markets, daily_slugs, fee_per_share, parse_market
from sandbox.polymarket.model import brier, log_loss, market_probability, prob_above, prob_touch, realized_vol
from sandbox.server import ResultsStore
from sandbox.types import Candle

H = 3_600_000
END = 1_792_080_000_000  # 2026-10-15 16:00 UTC = noon ET


def gamma(question, prices=("0.4", "0.6"), closed=False, end="2026-10-15T16:00:00Z", **extra):
    return {"id": extra.pop("id", "1"), "question": question, "outcomes": '["Yes", "No"]',
            "outcomePrices": json.dumps(list(prices)), "clobTokenIds": '["111", "222"]', "endDate": end,
            "closed": closed, "bestBid": extra.pop("bid", None), "bestAsk": extra.pop("ask", None), **extra}


# --- parsing -------------------------------------------------------------------------------------

def test_parse_the_three_market_kinds():
    above = parse_market(gamma("Will the price of Bitcoin be above $72,000 on October 15?"),
                         {"startDate": "2026-10-08T16:00:00Z"})
    assert (above.kind, above.direction, above.symbol, above.strike) == ("above", "up", "BTCUSDT", 72_000)
    assert above.window_end == END and above.window_end - above.window_start == 7 * 24 * H
    hit = parse_market(gamma("Will Ethereum dip to $1,750 on October 15?", end="2026-10-16T04:00:00Z"))
    assert (hit.kind, hit.direction, hit.symbol, hit.strike) == ("hit", "down", "ETHUSDT", 1_750)
    assert hit.window_end - hit.window_start == 24 * H
    long = parse_market(gamma("Will Bitcoin reach $150k by December 31, 2026?"), {"startDate": "2026-01-01T00:00:00Z"})
    assert long.strike == 150_000 and long.direction == "up"
    assert long.window_start == 1_767_225_600_000


def test_parse_ignores_other_markets_and_reads_outcomes():
    for q in ("Bitcoin Up or Down - October 15, 9:50PM-9:55PM ET", "Bitcoin all time high by October 15?",
              "Will Anthropic's market cap be less than $1.25T at market close on IPO day?"):
        assert parse_market(gamma(q)) is None
    q = "Will the price of Bitcoin be above $72,000 on October 15?"
    assert parse_market(gamma(q, ("1", "0"), closed=True)).outcome == 1
    assert parse_market(gamma(q, ("0", "1"), closed=True)).outcome == 0
    assert parse_market(gamma(q, ("0.5", "0.5"), closed=True)).outcome is None  # not resolved yet
    assert parse_market({**gamma(q), "clobTokenIds": "[]"}) is None


def test_daily_slugs_and_wrong_year_events_are_dropped():
    assert daily_slugs(date(2026, 4, 15), ["bitcoin"]) == [
        "bitcoin-above-on-april-15-2026", "bitcoin-above-on-april-15",
        "what-price-will-bitcoin-hit-on-april-15-2026", "what-price-will-bitcoin-hit-on-april-15"]

    class Fake(Client):
        def markets(self, slugs):
            this_year = parse_market(gamma("Will Bitcoin reach $80,000 on April 15?", end="2026-04-16T04:00:00Z", id="a"))
            last_year = parse_market(gamma("Will Bitcoin reach $80,000 on April 15?", end="2025-04-16T04:00:00Z", id="b"))
            return [this_year, last_year, this_year]

    assert [m.id for m in daily_markets(Fake(), date(2026, 4, 15))] == ["a"]


def test_fee_follows_polymarkets_crypto_formula():
    assert fee_per_share(0.5) == pytest.approx(0.0175)  # 100 shares at 50c pay $1.75
    assert fee_per_share(0.1) == pytest.approx(0.0063)


# --- model -----------------------------------------------------------------------------------------

def test_model_probabilities():
    t = 7 / 365
    assert prob_above(100, 100, 0.6, t) == pytest.approx(0.5 - 0.0, abs=0.02)
    assert prob_above(100, 120, 0.6, t) < 0.1 < prob_above(100, 90, 0.6, t)
    up, above = prob_touch(100, 110, 0.6, t), prob_above(100, 110, 0.6, t)
    assert up == pytest.approx(2 * above, rel=0.1)  # reflection principle: touching ~ twice finishing past
    assert prob_touch(100, 90, 0.6, t) > prob_touch(100, 80, 0.6, t)
    assert prob_touch(100, 110, 0.6, 0) == 0 and prob_above(100, 90, 0.6, 0) == 1
    assert market_probability("hit", "up", 100, 110, 0.6, 3 * H, touched=True) == 1
    assert market_probability("hit", "down", 85, 90, 0.6, 3 * H) == 1  # already below
    assert realized_vol([100, 101, 100, 101], 365) == pytest.approx(
        math.sqrt(365) * __import__("statistics").stdev([math.log(1.01), math.log(100 / 101), math.log(1.01)]))


def test_scores():
    assert brier([0.5, 0.5], [1, 0]) == 0.25 and brier([1, 0], [1, 0]) == 0
    assert log_loss([0.5], [1]) == pytest.approx(math.log(2)) == log_loss([0.5], [0])
    assert brier([], []) is None


# --- backtest ---------------------------------------------------------------------------------------

def hourly(symbol, closes, start):
    return [Candle(symbol, start + i * H, c, c * 1.002, c * 0.998, c, 1.0) for i, c in enumerate(closes)]


def test_prices_only_use_closed_bars():
    start = END - 300 * H
    p = bt.Prices({"BTCUSDT": hourly("BTCUSDT", [100.0 + i for i in range(300)], start)})
    assert p.spot("BTCUSDT", start + 10 * H) == 109.0  # the bar closing at that time, not the one opening
    assert p.vol("BTCUSDT", start + 10 * H, 7) is None  # not a week of history yet
    assert p.touched("BTCUSDT", start, start + 10 * H, "up", 109.0 * 1.001)
    assert not p.touched("BTCUSDT", start, start + 10 * H, "up", 111.0)


def test_price_at_never_looks_ahead_or_uses_stale_prices():
    hist = [(0, 0.2), (H, 0.3), (2 * H, 0.4)]
    assert bt.price_at(hist, H + 1) == 0.3 and bt.price_at(hist, H - 1) == 0.2
    assert bt.price_at(hist, 4 * H) is None  # over an hour old


def test_bet_pays_the_fee_and_spread_and_needs_an_edge():
    b = bt.bet(0.40, 0.30, half_spread=0.01, min_edge=0.05)
    assert b["side"] == "yes" and b["price"] == pytest.approx(0.31)
    cost = 0.31 + fee_per_share(0.31)
    assert b["expected_return"] == pytest.approx(0.40 / cost - 1) and b["shares"] == pytest.approx(100 / cost)
    assert bt.bet(0.32, 0.30, half_spread=0.01, min_edge=0.05) is None  # the fee eats a 2-point edge
    assert bt.bet(0.10, 0.30, half_spread=0.01, min_edge=0.05)["side"] == "no"
    assert bt.bet(0.10, 0.01, half_spread=0.0, min_edge=0.05) is None  # 1c longshots: skipped
    live = bt.bet(0.40, 0.30, half_spread=0.0, min_edge=0.05, yes_price=0.33, no_price=0.71)
    assert live["price"] == 0.33


class FakeClient(Client):
    def __init__(self, markets, histories, live=None):
        super().__init__()
        self._markets, self._hist, self._live = markets, histories, live or {}

    def markets(self, slugs):
        return self._markets if any("october-15" in s for s in slugs) else []

    def history(self, token, closed, start, end):
        return self._hist[token]

    def active_price_markets(self, pages=5):
        return []

    def _get(self, url, params):
        return self._live[url.rsplit("/", 1)[-1]]


def test_backtest_scores_model_and_market_and_counts_bets():
    q = "Will Bitcoin reach $105 on October 15?"
    m = parse_market({**gamma(q, ("1", "0"), closed=True, end="2026-10-16T04:00:00Z"), "clobTokenIds": '["t1", "t2"]'})
    decision = m.window_start + 2 * H
    client = FakeClient([m], {"t1": [(decision - 600_000, 0.10)]})
    start = decision - 200 * H
    closes = [100 * (1.01 if i % 2 else 0.99) for i in range(200)]
    res = bt.run(client, bt.Prices({"BTCUSDT": hourly("BTCUSDT", closes, start),
                                    "ETHUSDT": hourly("ETHUSDT", closes, start)}),
                 date(2026, 10, 15), date(2026, 10, 15), log=lambda *_: None)
    row = res["by_vol_mult"]["1"]["rows"][0]
    assert row["p_market"] == 0.10 and 0.10 < row["p_model"] < 1 and row["outcome"] == 1
    assert row["bet"]["side"] == "yes" and row["pnl"] > 0  # it bet YES and the market resolved YES
    o = res["by_vol_mult"]["1"]["overall"]
    assert o["contested"] == 1 and o["brier_market"] == pytest.approx(0.81) and o["brier_model"] < 0.81


# --- paper book -----------------------------------------------------------------------------------

def test_scan_place_settle_and_scorecard(tmp_path):
    now = 1_792_036_800_000 + 3 * H  # 2026-10-15 07:00 UTC, 3h into the ET day
    q = "Will Bitcoin reach $110 on October 15?"
    m = parse_market({**gamma(q, ("0.05", "0.95"), end="2026-10-16T04:00:00Z", bid="0.04", ask="0.06"), "id": "m1"})
    closes = [100 * (1.02 if i % 2 else 0.98) for i in range(400)]
    bars = [[now - (400 - i) * H, c, c * 1.001, c * 0.999, c] for i, c in enumerate(closes)]
    client = FakeClient([m], {})
    rows = book.scan(client, now_ms=now, hourly=lambda s, n: bars)
    assert len(rows) == 1 and rows[0]["bet"]["side"] == "yes" and rows[0]["bet"]["price"] == 0.06
    ledger = tmp_path / "bets.jsonl"
    assert len(book.place(rows, ledger, log=lambda *_: None)) == 1
    assert book.place(rows, ledger, log=lambda *_: None) == []  # one bet per market
    client._live["m1"] = {**gamma(q, ("1", "0"), closed=True, end="2026-10-16T04:00:00Z"), "id": "m1"}
    (s,) = book.settle(client, ledger, now_ms=m.window_end + H, log=lambda *_: None)
    assert s["won"] and s["pnl"] > 0
    assert book.settle(client, ledger, now_ms=m.window_end + H, log=lambda *_: None) == []
    card = book.scorecard(ledger, tmp_path / "polymarket-scorecard.json", scan_rows=rows)
    assert card["paper"]["settled"] == 1 and card["paper"]["wins"] == 1 and card["bets"][0]["settled"]["won"]
    assert ResultsStore(tmp_path).polymarket()["paper"]["pnl"] == pytest.approx(s["pnl"])


def test_long_markets_are_scanned_but_not_bet_by_default(tmp_path):
    row = {"time": 0, "p_model": 0.5, "p_market": 0.3, "spot": 1, "sigma": 1,
           "bet": {"side": "yes", "price": 0.31, "shares": 300, "fee": 1, "stake": 100, "expected_return": 0.5},
           "market": {"id": "x", "question": "q", "symbol": "BTCUSDT", "kind": "hit", "direction": "up", "strike": 1,
                      "window_start": 0, "window_end": 40 * 24 * H}}
    assert book.place([row], tmp_path / "a.jsonl", log=lambda *_: None) == []
    assert len(book.place([row], tmp_path / "b.jsonl", daily_only=False, log=lambda *_: None)) == 1
