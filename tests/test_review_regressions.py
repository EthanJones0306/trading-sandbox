"""One test per bug found in the independent review, reproducing the original failure."""
import json

import pytest

from sandbox import cli, data
from sandbox.data import bars_per_year, generate_gbm
from sandbox.engine import Account, Broker
from sandbox.replay import run_backtest
from sandbox.types import (
    Agent,
    Candle,
    ClosePosition,
    CostModel,
    Direction,
    FillKind,
    MarketOrder,
    OpenPosition,
    Side,
)

BPY = bars_per_year("1h")
FREE = CostModel(fee_bps=0, slippage_bps=0)


def bar(price, symbol="S", t=0):
    return Candle(symbol, t, price, price, price, price, 1.0)


class BuyAndHoldOne(Agent):
    def __init__(self, name="holder"):
        super().__init__(name)
        self.done = False

    def decide(self, market, portfolio):
        if self.done:
            return []
        self.done = True
        return [MarketOrder("AAA", Side.BUY, 1.0)]


# 1. Lookahead and tampering through the snapshot -----------------------------

class Peeker(Agent):
    """Tries to read the next bar through the snapshot's internals."""

    def decide(self, market, portfolio):
        nxt = market._candles["AAA"][market._index + 1]  # must not exist
        return [MarketOrder("AAA", Side.BUY, 0.01)] if nxt.close > nxt.open else []


class Tamperer(Agent):
    """Tries to rewrite prices other agents fill at, and wrecks its own record."""

    def decide(self, market, portfolio):
        series = market._candles["AAA"]
        series[-1] = Candle("AAA", series[-1].open_time, 0.01, 0.01, 0.01, 0.01, 1)
        series.append(Candle("AAA", 0, 0.01, 0.01, 0.01, 0.01, 1))
        return []


def test_snapshot_exposes_no_future_bars():
    result = run_backtest(generate_gbm(["AAA"], 50, seed=4), [Peeker()], bars_per_year=BPY, cost=FREE)
    (peeker,) = result.agents
    assert peeker.fills == []
    assert len(peeker.errors) == 49 and all("IndexError" in e for e in peeker.errors)


def test_agents_cannot_change_prices_for_others():
    candles = generate_gbm(["AAA"], 50, seed=4)
    alone = run_backtest(candles, [BuyAndHoldOne()], bars_per_year=BPY)
    together = run_backtest(candles, [Tamperer(), BuyAndHoldOne()], bars_per_year=BPY)
    assert together.agents[1].fills == alone.agents[0].fills
    assert together.agents[1].equity_curve == alone.agents[0].equity_curve
    assert together.agents[0].errors == []  # its record is rebuilt, the run carries on


# 2. NaN in the results file / CLI costs --------------------------------------

def test_nan_order_still_gives_strict_json():
    class NanAgent(Agent):
        def decide(self, market, portfolio):
            return [MarketOrder("AAA", Side.BUY, float("nan"))]

    result = run_backtest(generate_gbm(["AAA"], 5), [NanAgent()], bars_per_year=BPY)
    payload = json.dumps(result.to_dict(), allow_nan=False)
    assert json.loads(payload)["agents"][0]["rejections"][0]["order"]["quantity"] is None


@pytest.mark.parametrize("flag", ["--fee-bps", "--slippage-bps", "--cash"])
@pytest.mark.parametrize("value", ["nan", "inf"])
def test_cli_rejects_non_finite_numbers(flag, value, capsys):
    assert cli.main(["demo", "--bars", "20", "--agents", "buy_and_hold", flag, value]) == 2
    assert "finite" in capsys.readouterr().err


def test_cli_rejects_slippage_of_100_percent(capsys):
    assert cli.main(["demo", "--bars", "20", "--slippage-bps", "10000"]) == 2


# 3. Expected CLI failures exit cleanly ---------------------------------------

def test_cli_reports_binance_errors(monkeypatch, tmp_path, capsys):
    def fail(*args, **kwargs):
        raise data.BinanceError("HTTP 400: Invalid symbol")

    monkeypatch.setattr(data, "download", fail)
    code = cli.main(["download", "--symbols", "BTCUSD", "--start", "2025-01-01",
                     "--end", "2025-01-02", "--db", str(tmp_path / "m.db")])
    assert code == 2 and "Invalid symbol" in capsys.readouterr().err


def test_cli_reports_bad_db_path(tmp_path, capsys):
    blocker = tmp_path / "file"
    blocker.write_text("not a directory")
    code = cli.main(["run", "--symbols", "X", "--start", "2025-01-01", "--end", "2025-01-02",
                     "--db", str(blocker / "sub" / "m.db")])
    assert code == 2 and "error:" in capsys.readouterr().err


# 4. String sides/directions --------------------------------------------------

def test_string_sides_and_directions_are_understood():
    broker, acct = Broker(FREE), Account("a", 10_000)
    assert broker.execute(acct, MarketOrder("S", "BUY", 1), bar(100), 0).kind == FillKind.SPOT_BUY
    assert broker.execute(acct, MarketOrder("S", "Sell", 1), bar(100), 0).kind == FillKind.SPOT_SELL
    fill = broker.execute(acct, OpenPosition("S", "LONG", 100, 2), bar(100), 0)
    assert fill.kind == FillKind.OPEN_LONG
    assert acct.positions[fill.position_id].direction is Direction.LONG


def test_invalid_sides_and_directions_are_rejected():
    broker, acct = Broker(FREE), Account("a", 10_000)
    r1 = broker.execute(acct, MarketOrder("S", "hold", 1), bar(100), 0)
    r2 = broker.execute(acct, OpenPosition("S", "sideways", 100, 2), bar(100), 0)
    assert "side must be" in r1.reason and "direction must be" in r2.reason
    assert acct.cash == 10_000 and not acct.positions and not acct.holdings


# 5. Slippage alone no longer liquidates --------------------------------------

def test_close_near_liquidation_is_a_normal_close_when_market_never_got_there():
    broker, acct = Broker(CostModel(fee_bps=0, slippage_bps=50)), Account("a", 10_000)
    opened = broker.execute(acct, OpenPosition("S", Direction.LONG, 100, 100), bar(100), 0)
    pos = acct.positions[opened.position_id]
    assert pos.liquidation_price == pytest.approx(100.5 * (1 + 0.004 - 0.01))
    closed = broker.execute(acct, ClosePosition(pos.id), bar(100.197), 1)
    assert closed.kind == FillKind.CLOSE_LONG
    expected_back = 100 + pos.quantity * (100.197 * 0.995 - 100.5)
    assert expected_back > 0
    assert acct.cash == pytest.approx(9_900 + expected_back)


def test_close_after_market_gaps_through_liquidation_is_still_a_liquidation():
    broker, acct = Broker(FREE), Account("a", 10_000)
    opened = broker.execute(acct, OpenPosition("S", Direction.SHORT, 100, 10), bar(100), 0)
    liq = acct.positions[opened.position_id].liquidation_price
    closed = broker.execute(acct, ClosePosition(opened.position_id), bar(liq + 1), 1)
    assert closed.kind == FillKind.LIQUIDATION and acct.cash == 9_900


# 6. is covered in test_metrics.py (win rate net of entry fees) ----------------

# 7. Leverage that would liquidate instantly is rejected ----------------------

@pytest.mark.parametrize("direction", [Direction.LONG, Direction.SHORT])
def test_instant_liquidation_leverage_is_rejected(direction):
    broker, acct = Broker(CostModel(fee_bps=0, slippage_bps=50)), Account("a", 10_000)
    for lev in (500, 250, 200):
        r = broker.execute(acct, OpenPosition("S", direction, 100, lev), bar(100), 0)
        assert "too high" in r.reason, lev
    assert acct.cash == 10_000 and not acct.positions
    assert broker.execute(acct, OpenPosition("S", direction, 100, 100), bar(100), 0).position_id == 1
