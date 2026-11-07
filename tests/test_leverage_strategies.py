"""Leveraged long/short trading: partial closes, cross margin, funding, exposure sizing and the
three leveraged strategies. Synthetic prices only; nothing here touches the network."""
import math

import pytest

from sandbox.agents import HedgedMomentum, LeveredTrend, PairsTrading, make_agent
from sandbox.agents.catalog import explain
from sandbox.agents.pairs import hedge_ratio, spread_zscore
from sandbox.cli import main
from sandbox.data import CandleStore, parse_date
from sandbox.engine import Account, Broker
from sandbox.portfolio.leverage import (
    POSTING_LEVERAGE, clean_exposures, current_exposures, exposure_orders,
)
from sandbox.replay import Simulation, run_backtest
from sandbox.types import (
    Candle, ClosePosition, CostModel, Direction, FillKind, OpenPosition, PortfolioView, Rejection,
)
from tests.test_market_strategies import ctx_for, path, series
from tests.test_universe import Probe

D = 86_400_000
T0 = parse_date("2024-01-01")
FREE = CostModel(fee_bps=0, slippage_bps=0)


def bar(symbol="BTC", open_=100.0, high=None, low=None, close=None, t=0):
    close = open_ if close is None else close
    return Candle(symbol, t, open_, high or max(open_, close), low or min(open_, close), close, 1.0)


def daily(symbol, prices, start=0):
    return [Candle(symbol, T0 + (start + i) * D, p, p, p, p, 1000.0) for i, p in enumerate(prices)]


# --- broker: partial closes and cross margin -----------------------------------------

def test_partial_close_returns_its_share_and_keeps_the_rest():
    acct, broker = Account("a", 1_000), Broker(FREE)
    broker.execute(acct, OpenPosition("BTC", Direction.LONG, 100.0, 5.0), bar(open_=100), 0)  # 5 BTC
    fill = broker.execute(acct, ClosePosition(1, 2.0), bar(open_=110), 1)
    assert fill.kind == FillKind.CLOSE_LONG and fill.quantity == 2.0 and fill.realized_pnl == pytest.approx(20.0)
    assert acct.cash == pytest.approx(900 + 40 + 20)  # 2/5 of the margin plus the profit on 2 BTC
    left = acct.positions[1]
    assert left.quantity == pytest.approx(3.0) and left.margin == pytest.approx(60.0)
    assert left.liquidation_price == pytest.approx(100 * (1 + 0.004 - 1 / 5))
    assert isinstance(broker.execute(acct, ClosePosition(1, 4.0), bar(open_=110), 2), Rejection)
    broker.execute(acct, ClosePosition(1, 3.0), bar(open_=110), 3)
    assert acct.positions == {} and acct.cash == pytest.approx(1_050)


def test_cross_margin_counts_losses_beyond_a_positions_margin():
    isolated, cross = Account("i", 1_000), Account("c", 1_000, cross_margin=True)
    for acct in (isolated, cross):
        Broker(FREE).execute(acct, OpenPosition("BTC", Direction.SHORT, 100.0, 5.0), bar(open_=100), 0)
    prices = {"BTC": 130.0}  # the short has lost 150 on 100 of margin
    assert isolated.equity(prices) == pytest.approx(900)  # an isolated position loses at most its margin
    assert cross.equity(prices) == pytest.approx(850)
    fill = Broker(FREE).execute(cross, ClosePosition(1), bar(open_=130), 1)  # closing takes the loss from cash
    assert fill.kind == FillKind.CLOSE_SHORT and cross.cash == pytest.approx(850)


def test_cross_margin_liquidates_the_whole_account_not_a_leg():
    acct, broker = Account("c", 1_000, cross_margin=True), Broker(CostModel(0, 0, maintenance_rate=0.01))
    broker.execute(acct, OpenPosition("ALT", Direction.LONG, 400.0, 5.0), bar("ALT", 10), 0)   # 200 ALT
    broker.execute(acct, OpenPosition("BTC", Direction.SHORT, 400.0, 5.0), bar("BTC", 100), 0)  # 20 BTC
    # BTC +30% would liquidate an isolated 5x short, but the ALT long made as much: no liquidation.
    hedged = {"ALT": bar("ALT", 13, t=1), "BTC": bar("BTC", 130, t=1)}
    assert broker.check_liquidations(acct, hedged, 1) == []
    # Both legs lose: the account no longer covers its maintenance margin.
    crash = {"ALT": bar("ALT", 6, low=5.0, t=2), "BTC": bar("BTC", 140, high=150.0, t=2)}
    fills = broker.check_liquidations(acct, crash, 2)
    assert [f.kind for f in fills] == [FillKind.LIQUIDATION] * 2 and acct.positions == {} and acct.cash == 0


def test_cross_margin_can_open_against_unrealized_profit():
    acct, broker = Account("c", 100, cross_margin=True), Broker(FREE)
    broker.execute(acct, OpenPosition("BTC", Direction.LONG, 100.0, 2.0), bar(open_=100), 0)  # all cash posted
    acct.marks = {"BTC": 150.0}  # +100 unrealized
    assert acct.free_margin() == pytest.approx(100)
    fill = broker.execute(acct, OpenPosition("BTC", Direction.LONG, 50.0, 2.0), bar(open_=150), 1)
    assert fill.kind == FillKind.OPEN_LONG and acct.cash == pytest.approx(-50)
    isolated = Account("i", 100)
    broker.execute(isolated, OpenPosition("BTC", Direction.LONG, 100.0, 2.0), bar(open_=100), 0)
    isolated.marks = {"BTC": 150.0}
    assert isolated.free_margin() == 0


# --- funding --------------------------------------------------------------------------

class Script(Probe):
    def __init__(self, script, cross=False):
        super().__init__(script)
        self.cross_margin = cross


def test_funding_is_paid_by_longs_and_received_by_shorts():
    candles = {"BTC": daily("BTC", [100.0] * 6)}
    funding = {"BTC": [(T0 + d * D + h * 3_600_000, 0.001) for d in range(6) for h in (0, 8, 16)]}
    long_, short = Script({0: [OpenPosition("BTC", Direction.LONG, 500.0, 2.0)]}), \
        Script({0: [OpenPosition("BTC", Direction.SHORT, 500.0, 2.0)]})
    long_.name, short.name = "L", "S"
    sim = Simulation(candles, [long_, short], bars_per_year=365, cost=FREE, funding=funding)
    sim.run()
    # Open at day 1's open; 3 payments a day on 10 BTC x $100 at 0.1% = $3 a day, for days 1-5.
    assert sim.funding_paid == pytest.approx([15.0, -15.0])
    assert sim.accounts[0].positions[1].margin == pytest.approx(485)
    assert sim.accounts[1].positions[1].margin == pytest.approx(515)
    p = sim.accounts[0].positions[1]
    assert p.liquidation_price == pytest.approx(100 * 1.004 - 485 / 10)
    assert sim.result().agents[0].extra["funding_paid"] == pytest.approx(15.0)


def test_funding_does_not_liquidate_a_position_in_profit():
    prices = [100.0, 100.0] + [100.0 * 1.5 ** i for i in range(1, 6)]
    candles = {"BTC": daily("BTC", prices)}
    funding = {"BTC": [(T0 + d * D, 0.2) for d in range(len(prices))]}  # absurdly high: eats the margin
    agent = Script({0: [OpenPosition("BTC", Direction.LONG, 100.0, 2.0)]})
    sim = Simulation(candles, [agent], bars_per_year=365, cost=FREE, funding=funding)
    sim.run()
    p = sim.accounts[0].positions[1]
    assert p.margin < 0 and not any(f.kind == FillKind.LIQUIDATION for f in agent.fills)
    assert sim.accounts[0].equity({"BTC": prices[-1]}) > 1_000


def test_no_lever_or_short_before_a_perpetual_market():
    candles = {"BTC": daily("BTC", [100.0] * 5), "ALT": daily("ALT", [1.0] * 5)}
    funding = {"BTC": [(T0 + 3 * D, 0.0001)]}  # BTC's perpetual opens on day 3; ALT never has one
    agent = Script({0: [OpenPosition("BTC", Direction.SHORT, 10.0, 2.0)],
                    3: [OpenPosition("BTC", Direction.SHORT, 10.0, 2.0), OpenPosition("ALT", Direction.LONG, 1.0, 2.0)]})
    Simulation(candles, [agent], bars_per_year=365, cost=FREE, funding=funding).run()
    assert [r.reason.split(" (")[0] for r in agent.rejects] == [
        "BTC has no perpetual futures market at this time", "ALT has no perpetual futures market at this time"]
    assert [f.kind for f in agent.fills] == [FillKind.OPEN_SHORT]


def test_snapshots_list_the_perpetual_markets():
    seen = []

    class Look(Probe):
        def decide(self, market, portfolio):
            seen.append(market.perps)
            return []

    candles = {"BTC": daily("BTC", [100.0] * 4), "ALT": daily("ALT", [1.0] * 4)}
    Simulation(candles, [Look()], bars_per_year=365, funding={"BTC": [(T0 + 2 * D, 0.0)]}).run()
    assert seen == [frozenset(), frozenset(), {"BTC"}, {"BTC"}]
    seen.clear()
    Simulation(candles, [Look()], bars_per_year=365).run()
    assert seen == [None] * 4  # no funding data: no restriction


# --- exposure sizing -----------------------------------------------------------------------

def view(cash, positions=(), equity=None, prices=None):
    from sandbox.engine.account import position_pnl

    eq = equity if equity is not None else cash + sum(p.margin + position_pnl(p, prices[p.symbol]) for p in positions)
    return PortfolioView(cash=cash, holdings={}, positions=tuple(positions), equity=eq)


def test_exposure_orders_open_grow_shrink_flip_and_exit():
    from sandbox.types import LeveragedPosition

    prices = {"BTC": 100.0, "ETH": 10.0}
    opens = exposure_orders(view(1_000), prices, {"BTC": 1.5, "ETH": -0.5}, max_leverage=2)
    assert [(o.symbol, o.direction, round(o.margin, 6), o.leverage) for o in opens] == [
        ("BTC", Direction.LONG, 1_500 / POSTING_LEVERAGE, POSTING_LEVERAGE),
        ("ETH", Direction.SHORT, 500 / POSTING_LEVERAGE, POSTING_LEVERAGE)]

    def pos(i, symbol, direction, qty, entry):
        return LeveragedPosition(i, symbol, direction, qty, entry, 5.0, qty * entry / 5, 0.0, 0)

    held = [pos(1, "BTC", Direction.LONG, 15.0, 100.0), pos(2, "ETH", Direction.SHORT, 50.0, 10.0)]
    book = view(600, held, prices=prices)
    assert current_exposures(book, prices) == pytest.approx({"BTC": 1.5, "ETH": -0.5})
    assert exposure_orders(book, prices, {"BTC": 1.55, "ETH": -0.5}, max_leverage=2) == []  # under min_trade
    grow = exposure_orders(book, prices, {"BTC": 2.0, "ETH": -0.5}, max_leverage=3)
    assert len(grow) == 1 and grow[0].direction == Direction.LONG and grow[0].margin == pytest.approx(500 / 5)
    shrink = exposure_orders(book, prices, {"BTC": 0.5, "ETH": -0.5}, max_leverage=2)
    assert shrink == [ClosePosition(1, pytest.approx(10.0))]
    flip = exposure_orders(book, prices, {"BTC": 1.5, "ETH": 0.5}, max_leverage=2)
    assert flip[0] == ClosePosition(2) and flip[1].symbol == "ETH" and flip[1].direction == Direction.LONG
    assert exposure_orders(book, prices, {}, max_leverage=2) == [ClosePosition(1), ClosePosition(2)]


def test_clean_exposures_caps_gross_leverage():
    assert clean_exposures({"A": 3.0, "B": -1.0}, ["A", "B"], 2.0) == pytest.approx({"A": 1.5, "B": -0.5})
    with pytest.raises(ValueError):
        clean_exposures({"C": 1.0}, ["A"], 2.0)


# --- strategies -------------------------------------------------------------------------------

def test_levered_trend_is_long_or_short_and_sized_to_its_vol_target():
    n = 220
    up = {"BTC": series("BTC", [100 * 1.003 ** i * (1.02 if i % 2 else 0.98) for i in range(n)])}
    down = {"BTC": series("BTC", [100 * 0.997 ** i * (1.02 if i % 2 else 0.98) for i in range(n)])}
    w = LeveredTrend(target_vol=0.5, max_leverage=3).target_exposures(ctx_for(up))
    closes = [c.close for c in up["BTC"][-31:]]
    rets = [math.log(b / a) for a, b in zip(closes, closes[1:])]
    m = sum(rets) / 30
    vol = math.sqrt(sum((r - m) ** 2 for r in rets) / 29) * math.sqrt(365)
    assert w == pytest.approx({"BTC": min(3, 0.5 / vol)})
    assert LeveredTrend().target_exposures(ctx_for(down))["BTC"] < 0
    assert LeveredTrend(allow_short=0).target_exposures(ctx_for(down)) == {}
    assert LeveredTrend(target_vol=5.0, max_leverage=2).target_exposures(ctx_for(up)) == {"BTC": 2}


def test_pairs_shorts_the_rich_side_and_exits_when_the_gap_closes():
    n = 80
    btc = [100 * math.exp(0.02 * math.sin(i / 3)) for i in range(n)]
    alt = [10 * (b / 100) ** 1.5 * math.exp(0.01 * math.sin(i)) for i, b in enumerate(btc)]
    beta = hedge_ratio(alt[-61:], btc[-61:])
    assert beta == pytest.approx(1.5, abs=0.2)
    too_far = alt[:-1] + [alt[-1] * 1.08]  # z ~6: beyond the stop, the relationship may have broken
    assert PairsTrading(n_pairs=1).target_exposures(
        ctx_for({"BTC": series("BTC", btc), "ALT": series("ALT", too_far)})) == {}
    rich = alt[:-1] + [alt[-1] * 1.03]  # the alt jumps 3% on its own: its spread is stretched (z ~3)
    agent = PairsTrading(n_pairs=1, max_leverage=2)
    data = {"BTC": series("BTC", btc), "ALT": series("ALT", rich)}
    z = spread_zscore(rich[-61:], btc[-61:], hedge_ratio(rich[-61:], btc[-61:]))
    assert z > 2
    w = agent.target_exposures(ctx_for(data))
    assert w["ALT"] < 0 < w["BTC"]  # short the rich alt, long its hedge
    b = hedge_ratio(rich[-61:], btc[-61:])
    assert abs(w["ALT"]) + abs(w["BTC"]) == pytest.approx(2 / (1 + b) * (1 + b))
    assert agent.summary()["open_pairs"] == {"ALT": "short coin / long anchor"}
    back = {"BTC": series("BTC", btc + [btc[-1]]), "ALT": series("ALT", rich + [alt[-1] * 1.006])}
    assert agent.target_exposures(ctx_for(back)) == {}  # the gap closed: flat


def test_hedged_momentum_is_market_neutral_by_beta():
    n = 80
    btc = [100 * 1.01 ** i * (1.03 if i % 2 else 0.97) for i in range(n)]
    strong = [10 * (b / 100) ** 2 * 1.01 ** i for i, b in enumerate(btc)]  # beta ~2 plus its own trend
    data = {"BTC": series("BTC", btc), "S": series("S", strong)}
    agent = HedgedMomentum(top_k=1)
    w = agent.target_exposures(ctx_for(data))
    assert w["S"] == pytest.approx(1.0) and w["BTC"] == pytest.approx(-2.0, abs=0.1)
    assert agent.target_exposures(ctx_for(data)) is None  # inside its 7-day holding period


def test_leveraged_strategy_end_to_end_with_funding_and_costs():
    n = 300
    prices = [100 * 1.004 ** i for i in range(200)] + [100 * 1.004 ** 200 * 0.99 ** i for i in range(1, n - 199)]
    candles = {"BTC": daily("BTC", prices)}
    funding = {"BTC": [(T0 + d * D, 0.0001) for d in range(n)]}
    agent = make_agent("levered_trend:trend_days=50,max_leverage=2")
    agent.rebalance_every = 1
    r = run_backtest(candles, [agent], bars_per_year=365, cost=CostModel(5, 5), funding=funding,
                     start_index=60).agents[0]
    kinds = {f.kind for f in r.fills}
    assert r.errors == [] and r.rejections == []
    assert FillKind.OPEN_LONG in kinds and FillKind.OPEN_SHORT in kinds  # rode the rise, then shorted the fall
    assert r.metrics.total_return > 0 and r.extra["funding_paid"] != 0


def test_catalog_and_factory_know_the_leveraged_strategies():
    assert make_agent("pairs:n_pairs=3,max_leverage=1.5").name == "PairsTrading(n_pairs=3,max_leverage=1.5)"
    e = explain("hedged_momentum:short_losers=1")
    assert e["title"] == "Hedged altcoin momentum" and "capped at 3x" in e["rule"]
    with pytest.raises(ValueError):
        make_agent("levered_trend:max_leverage=0")


def test_cli_downloads_and_uses_funding(tmp_path, monkeypatch, capsys):
    import sandbox.data as data_mod

    monkeypatch.setattr(data_mod, "fetch_klines", lambda s, i, a, b, session=None: daily(s, [100.0 + k for k in range(40)]))
    monkeypatch.setattr(data_mod, "fetch_funding",
                        lambda s, a, b, session=None: [(T0 + d * D, 0.0002) for d in range(40)] if s == "BTCUSDT" else [])
    db = str(tmp_path / "m.db")
    assert main(["download", "--symbols", "BTCUSDT", "ETHUSDT", "--interval", "1d", "--start", "2024-01-01",
                 "--end", "2024-02-10", "--db", db, "--funding"]) == 0
    printed = capsys.readouterr().out
    assert "BTCUSDT funding: 40 rates" in printed and "ETHUSDT funding: 0 rates (no perpetual market)" in printed
    with CandleStore(db) as store:
        assert len(store.load_funding("BTCUSDT")) == 40 and store.load_funding("ETHUSDT") == []
    out = tmp_path / "r.json"
    assert main(["run", "--funding", "--symbols", "BTCUSDT", "ETHUSDT", "--interval", "1d", "--start", "2024-01-02",
                 "--end", "2024-02-10", "--db", db, "--agents", "levered_trend:trend_days=5,vol_days=5",
                 "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "no perpetual market data for ETHUSDT" in printed and "funding: LeveredTrend" in printed
    import json
    assert json.loads(out.read_text())["run"]["funding"] is True
