"""Ethan's trades: your own paper trades at live prices, the CLI and the dashboard API. Prices are faked."""
import json
import urllib.error
import urllib.request

import pytest

from sandbox.cli import main
from sandbox.manual import trades as manual
from sandbox.server import make_server


class Quotes:
    def __init__(self, prices):
        self.prices = dict(prices)

    def __call__(self, symbol):
        if symbol not in self.prices:
            raise manual.TradeError(f"no price for {symbol}")
        return {"price": self.prices[symbol], "time": 1, "source": "test"}


def test_short_and_long_pnl_with_costs(tmp_path):
    ledger, q = tmp_path / "t.jsonl", Quotes({"NVDA": 160.0, "BTCUSDT": 70_000.0})
    short = manual.open_trade(ledger, symbol="nvda", side="short", amount=1000, note="Huang out", price_of=q)
    assert short["symbol"] == "NVDA" and short["quantity"] == pytest.approx(6.25) and short["fee"] == pytest.approx(0.2)
    long = manual.open_trade(ledger, symbol="BTCUSDT", side="long", amount=700, price_of=q)
    assert long["fee"] == pytest.approx(700 * 0.0015)
    q.prices.update(NVDA=150.0, BTCUSDT=77_000.0)  # NVDA -6.25%, BTC +10%
    book = manual.book(ledger, price_of=q)
    by = {t["symbol"]: t for t in book["trades"]}
    assert by["NVDA"]["pnl"] == pytest.approx(6.25 * 10 - 0.2)
    assert by["BTCUSDT"]["pnl"] == pytest.approx(0.01 * 7000 - 1.05)
    closed = manual.close_trade(ledger, short["id"], note="took profit", price_of=q)
    assert closed["pnl"] == pytest.approx(62.5 - 0.2 - 6.25 * 150 * 0.0002)
    s = manual.book(ledger, price_of=q)["summary"]
    assert s["open"] == 1 and s["closed"] == 1 and s["wins"] == 1 and s["realized_pnl"] == pytest.approx(closed["pnl"])
    with pytest.raises(manual.TradeError, match="already closed"):
        manual.close_trade(ledger, short["id"], price_of=q)


def test_validation_and_stop_flags(tmp_path):
    ledger, q = tmp_path / "t.jsonl", Quotes({"NVDA": 160.0})
    for kw, msg in (({"symbol": "nv da"}, "bad symbol"), ({"side": "up"}, "long or short"), ({"amount": -5}, "positive"),
                    ({"amount": 1e9}, "between"), ({"stop": 150}, "short stop must be above"),
                    ({"target": 170}, "short target must be below"), ({"symbol": "XYZ"}, "no price")):
        args = {"symbol": "NVDA", "side": "short", "amount": 100, **kw}
        with pytest.raises(manual.TradeError, match=msg):
            manual.open_trade(ledger, price_of=q, **args)
    t = manual.open_trade(ledger, symbol="NVDA", side="short", amount=100, stop=170, target=140, price_of=q)
    q.prices["NVDA"] = 171.0
    assert manual.book(ledger, price_of=q)["trades"][0]["hit"] == "stop"
    q.prices["NVDA"] = 139.0
    assert manual.book(ledger, price_of=q)["trades"][0]["hit"] == "target"
    assert manual.read(ledger)[0]["id"] == t["id"]


def test_a_failed_price_still_shows_the_trade(tmp_path):
    ledger = tmp_path / "t.jsonl"
    manual.open_trade(ledger, symbol="NVDA", side="long", amount=100, price_of=Quotes({"NVDA": 10.0}))
    (t,) = manual.book(ledger, price_of=Quotes({}))["trades"]
    assert t["pnl"] is None and t["mark_error"] == "TradeError"


def test_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(manual, "live_price", Quotes({"NVDA": 200.0}))
    ledger = str(tmp_path / "t.jsonl")
    assert main(["mytrades", "open", "NVDA", "short", "500", "--note", "test", "--ledger", ledger]) == 0
    tid = manual.read(ledger)[0]["id"]
    assert main(["mytrades", "list", "--ledger", ledger]) == 0
    assert "short NVDA" in capsys.readouterr().out
    assert main(["mytrades", "close", tid, "--ledger", ledger]) == 0
    assert main(["mytrades", "close", tid, "--ledger", ledger]) == 2


# --- the dashboard API ----------------------------------------------------------------------

@pytest.fixture
def server(tmp_path):
    import threading

    q = Quotes({"NVDA": 160.0})
    srv = make_server(tmp_path, "127.0.0.1", 0, manual_ledger=tmp_path / "m.jsonl", price_of=q, price_ttl=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", q
    srv.shutdown()
    srv.server_close()


def call(url, body=None, headers=None):
    data = None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", **(headers or {})},
                                 method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_api_open_list_close(server):
    base, q = server
    status, t = call(f"{base}/api/mytrades", {"action": "open", "symbol": "NVDA", "side": "short", "amount": 1000,
                                              "note": "Huang stepped down"})
    assert status == 201 and t["price"] == 160.0
    q.prices["NVDA"] = 152.0
    status, book = call(f"{base}/api/mytrades")
    assert status == 200 and book["summary"]["open"] == 1 and book["trades"][0]["pnl"] > 0
    assert call(f"{base}/api/mytrades", {"action": "close", "id": t["id"]})[0] == 201
    assert call(f"{base}/api/mytrades", {"action": "open", "symbol": "NVDA", "side": "sideways", "amount": 1})[0] == 400


def test_api_refuses_other_sites_and_bad_bodies(server):
    base, _ = server
    ok = {"action": "open", "symbol": "NVDA", "side": "long", "amount": 10}
    assert call(f"{base}/api/mytrades", ok, {"Origin": "https://evil.example"})[0] == 403
    assert call(f"{base}/api/mytrades", ok, {"Sec-Fetch-Site": "cross-site"})[0] == 403
    assert call(f"{base}/api/mytrades", ok, {"Content-Type": "text/plain"})[0] == 415
    assert call(f"{base}/api/mytrades", b"[1, 2]")[0] == 400
    assert call(f"{base}/api/mytrades", b"x" * 20_000)[0] == 413
    assert call(f"{base}/api/runs", ok)[0] == 404  # nothing else can be written
    assert call(f"{base}/api/mytrades", ok, {"Origin": base})[0] == 201  # the dashboard itself
