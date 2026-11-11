"""Every trading decision is logged with the agent's reasoning."""
import pytest

from sandbox.agents import REGISTRY, make_agent
from sandbox.data import generate_gbm
from sandbox.polymarket import book
from sandbox.polymarket.markets import parse_market
from sandbox.replay import run_backtest
from sandbox.swarm import build_swarm
from sandbox.types import Agent, MarketOrder, Side
from tests.test_polymarket import gamma

DAILY = 365


def data(days=420, seed=3):
    return generate_gbm(["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT"], days, "1d", seed=seed, annual_vol=0.8)


class Quiet(Agent):
    def decide(self, market, portfolio):
        self.reason = "no trade: this must not be logged"
        return []


class Once(Agent):
    def __init__(self):
        super().__init__("Once")
        self.done = False

    def on_start(self, symbols):
        self.done = False

    def decide(self, market, portfolio):
        if self.done:
            return []
        self.done = True
        self.reason = "testing"
        return [MarketOrder("BTCUSDT", Side.BUY, 0.01)]


def test_only_decisions_that_trade_are_logged_with_their_orders():
    r = {a.name: a for a in run_backtest(data(30), [Quiet(), Once()], bars_per_year=DAILY).agents}
    assert r["Quiet"].extra["decision_log"] == []
    (entry,) = r["Once"].extra["decision_log"]
    assert entry["orders"] == ["buy 0.01 BTCUSDT"] and entry["reason"] == "testing"
    assert r["Once"].fills[0].time > entry["time"]  # filled at the next bar's open


@pytest.mark.parametrize("key", [k for k in REGISTRY if k not in ("news_trader", "basis_trade", "random")])
def test_every_strategy_explains_every_trade(key):
    agent = make_agent(key)
    result = run_backtest(data(), [agent], bars_per_year=DAILY, start_index=300).agents[0]
    log = result.extra["decision_log"]
    assert len(log) == len({f.time for f in result.fills}) or not result.fills  # one entry per trading decision
    assert all(e["reason"] and len(e["reason"]) > 20 for e in log), [e for e in log if not e["reason"]][:1]


def test_most_strategies_trade_on_the_sample_data():
    traded = [k for k in REGISTRY if k not in ("news_trader", "basis_trade", "random")
              and run_backtest(data(), [make_agent(k)], bars_per_year=DAILY, start_index=300).agents[0].fills]
    assert len(traded) >= 14, traded


def test_reasons_carry_numbers_and_risk_notes():
    agent = make_agent("dual_momentum:target_vol=0.2")
    log = run_backtest(data(), [agent], bars_per_year=DAILY, start_index=300).agents[0].extra["decision_log"]
    reason = log[0]["reason"]
    assert "30-day returns:" in reason and "%" in reason and "Targets:" in reason
    assert any("Volatility target:" in e["reason"] for e in log)
    regime = make_agent("risk_parity:regime_days=50")
    logs = run_backtest(data(), [regime], bars_per_year=DAILY, start_index=60).agents[0].extra["decision_log"]
    assert any(e["reason"].startswith("Holding every asset") for e in logs)
    sells = [e for e in logs if "Regime filter:" in e["reason"]]
    assert sells and all(o.startswith("sell") for e in sells for o in e["orders"])
    assert "below its 50-day average" in sells[0]["reason"]


def test_swarm_reasons_name_the_allocation_and_specialists_and_are_deterministic():
    swarm = build_swarm("momentum", ["dual_momentum", "sma_trend"])
    d = data()
    first = run_backtest(d, [swarm], bars_per_year=DAILY, start_index=300).agents[0].extra["decision_log"]
    assert first and "Shares:" in first[0]["reason"] and "DualMomentum:" in first[0]["reason"]
    again = run_backtest(d, [swarm], bars_per_year=DAILY, start_index=300).agents[0].extra["decision_log"]
    assert again == first


def test_polymarket_bets_record_why():
    m = parse_market({**gamma("Will Bitcoin reach $76,000 on November 11?", end="2026-11-12T05:00:00Z"), "id": "m"})
    offer = {"side": "yes", "price": 0.085, "expected_return": 1.03}
    why = book.explain_bet(m, 74_519.6, 0.42, 10.9, False, 0.184, 0.062, 0.085, offer)
    assert "BTC is at $74,519.6 (+2.0% to the strike)" in why and "42% yearly volatility" in why
    assert "chance of BTC reaching $76,000 is 18.4%" in why and "Buying YES at 0.085" in why
