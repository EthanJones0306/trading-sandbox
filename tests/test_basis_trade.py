"""The cash-and-carry basis trade, and the engine features it relies on: funding visible to
strategies, spot as collateral under cross margin, and hedges valued at one price."""
import pytest

from sandbox.agents import BasisTrade, make_agent
from sandbox.agents.basis_trade import INVESTED, funding_apr
from sandbox.agents.catalog import explain
from sandbox.engine import Account, Broker
from sandbox.replay import Simulation, run_backtest
from sandbox.types import Candle, CostModel, Direction, FillKind, MarketOrder, OpenPosition, Side
from tests.test_leverage_strategies import FREE, T0, bar, daily
from tests.test_universe import Probe

D = 86_400_000


def funding_every_8h(rate, days, start_day=0):
    return [(T0 + d * D + h * 3_600_000, rate) for d in range(start_day, days) for h in (0, 8, 16)]


# --- engine -----------------------------------------------------------------------------

def test_strategies_see_funding_paid_up_to_the_end_of_the_closed_bar():
    seen = []

    class Look(Probe):
        def decide(self, market, portfolio):
            seen.append(market.funding("BTC", 1))
            return []

    candles = {"BTC": daily("BTC", [100.0] * 3)}
    rates = [(T0 + h * 3_600_000, 0.001 * (h + 1)) for h in (0, 8, 16, 24, 32)]
    Simulation(candles, [Look()], bars_per_year=365, funding={"BTC": rates}).run()
    assert seen[0] == rates[:3]  # day 0's three payments, nothing from day 1
    assert seen[1] == rates[3:]  # the last day only (days=1)
    seen.clear()
    Simulation(candles, [Look()], bars_per_year=365).run()
    assert seen == [[], [], []]  # no funding data


def test_cross_margin_values_a_hedge_at_one_price():
    acct, broker = Account("c", 1_000, cross_margin=True), Broker(CostModel(0, 0, maintenance_rate=0.01))
    broker.execute(acct, MarketOrder("BTC", Side.BUY, 8.0), bar(open_=100), 0)  # $800 spot
    broker.execute(acct, OpenPosition("BTC", Direction.SHORT, 160.0, 5.0), bar(open_=100), 0)  # 8 BTC short
    # A day ranging from 50 to 200: the old test (spot at the low AND short at the high) would
    # see -$400 - $800 and liquidate; netted, the hedge is flat and safe.
    assert broker.check_liquidations(acct, {"BTC": bar(open_=100, high=200.0, low=50.0, t=1)}, 1) == []


def test_spot_counts_as_collateral_under_cross_margin():
    acct = Account("c", 1_000, cross_margin=True)
    Broker(FREE).execute(acct, MarketOrder("BTC", Side.BUY, 9.0), bar(open_=100), 0)
    acct.marks = {"BTC": 100.0}
    assert acct.free_margin() == pytest.approx(100 + 0.9 * 900)
    plain = Account("i", 1_000)
    Broker(FREE).execute(plain, MarketOrder("BTC", Side.BUY, 9.0), bar(open_=100), 0)
    assert plain.free_margin() == pytest.approx(100)


# --- the strategy ---------------------------------------------------------------------------

def run(prices, rate, agents, days=None, costs=FREE, symbols=("BTC",), perp_from=0):
    days = days or len(prices)
    candles = {s: daily(s, prices) for s in symbols}
    funding = {s: funding_every_8h(rate if not callable(rate) else rate(s), days, perp_from) for s in symbols}
    for a in agents:
        a.rebalance_every = 1
    return run_backtest(candles, agents, bars_per_year=365, cost=costs, funding=funding)


def test_enters_with_matched_legs_and_collects_funding_with_no_price_risk():
    prices = [100.0 * (1.1 if i % 2 else 0.9) ** (i % 7) for i in range(60)]  # wild daily swings
    # Crypto trades around the clock: each day opens at the previous close.
    candles = {"BTC": [Candle("BTC", T0 + i * D, prices[i - 1] if i else p, max(p, prices[i - 1] if i else p),
                              min(p, prices[i - 1] if i else p), p, 1000.0) for i, p in enumerate(prices)]}
    agent = BasisTrade()
    agent.rebalance_every = 1
    r = run_backtest(candles, [agent], bars_per_year=365, cost=FREE,
                     funding={"BTC": funding_every_8h(0.0003, 60)}).agents[0]  # ~33% a year
    buy = next(f for f in r.fills if f.kind == FillKind.SPOT_BUY)
    short = next(f for f in r.fills if f.kind == FillKind.OPEN_SHORT)
    assert buy.time == short.time and buy.quantity == pytest.approx(short.quantity)
    assert buy.quantity * buy.price == pytest.approx(10_000 * INVESTED, rel=1e-6)  # open = last close
    assert r.errors == [] and r.rejections == []
    received = -r.extra["funding_paid"]
    assert received > 0
    # Prices swung up to 2x, yet equity only moved by the funding earned (no price exposure).
    assert r.metrics.final_equity == pytest.approx(10_000 + received, rel=0.02)


def test_waits_in_cash_until_funding_is_worth_it_and_leaves_when_it_turns_negative():
    prices = [100.0] * 40

    def rate(s):
        return 0.0

    candles = {"BTC": daily("BTC", prices)}
    funding = {"BTC": [(T0 + d * D + h * 3_600_000, 0.0001 if d < 20 else -0.0002)
                       for d in range(40) for h in (0, 8, 16)]}
    agent = BasisTrade(min_apr=0.2)  # 0.01% x 3 x 365 = ~11%/yr: not enough
    agent.rebalance_every = 1
    assert run_backtest(candles, [agent], bars_per_year=365, cost=FREE, funding=funding).agents[0].fills == []
    agent = BasisTrade(min_apr=0.05)
    agent.rebalance_every = 1
    r = run_backtest(candles, [agent], bars_per_year=365, cost=FREE, funding=funding).agents[0]
    kinds = [f.kind for f in r.fills]
    assert kinds[:2] == [FillKind.SPOT_BUY, FillKind.OPEN_SHORT]
    assert FillKind.SPOT_SELL in kinds and FillKind.CLOSE_SHORT in kinds  # left when funding went negative
    assert agent.carrying == {} and agent.entries == 1


def test_carries_the_coins_with_the_best_funding():
    agent = BasisTrade(n_assets=2, universe_size=3)
    best = {"BTC": 0.0001, "ETH": 0.0004, "SOL": 0.0003}
    r = run([100.0] * 20, lambda s: best[s], [agent], symbols=("BTC", "ETH", "SOL")).agents[0]
    assert {f.symbol for f in r.fills} == {"ETH", "SOL"} and set(agent.carrying) == {"ETH", "SOL"}


def test_nothing_happens_before_the_perpetual_market_opens():
    agent = BasisTrade(min_apr=-1, exit_apr=-1)
    r = run([100.0] * 20, 0.0001, [agent], perp_from=10).agents[0]
    assert min(f.time for f in r.fills) > T0 + 10 * D


def test_resizing_keeps_the_legs_matched():
    prices = [100.0] * 5 + [50.0] * 10 + [200.0] * 10  # halves (wants to grow), then quadruples (trims)
    agent = BasisTrade(min_apr=-1, exit_apr=-1)
    r = run(prices, 0.0001, [agent], costs=CostModel(10, 5)).agents[0]
    spot = short = 0.0
    for f in r.fills:
        spot += {FillKind.SPOT_BUY: f.quantity, FillKind.SPOT_SELL: -f.quantity}.get(f.kind, 0.0)
        short += {FillKind.OPEN_SHORT: f.quantity, FillKind.CLOSE_SHORT: -f.quantity}.get(f.kind, 0.0)
    assert r.errors == [] and r.rejections == []
    assert spot == pytest.approx(short, rel=0.02) and spot > 0
    assert any(f.kind == FillKind.SPOT_SELL for f in r.fills)  # trimmed after the price quadrupled


def test_funding_apr_and_catalog():
    class M:
        def funding(self, symbol, days):
            return [(0, 0.0001)] * 21  # 7 days x 3

    assert funding_apr(M(), "BTC", 7) == pytest.approx(0.0001 * 21 * 365 / 7)
    assert explain("basis_trade:n_assets=3,universe_size=10")["title"] == "Basis trade (cash and carry)"
    assert make_agent("basis_trade:min_apr=0.1").name == "BasisTrade(min_apr=0.1)"
    with pytest.raises(ValueError):
        BasisTrade(min_apr=0.0, exit_apr=0.1)
