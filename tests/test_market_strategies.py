"""The market researcher, the regime filter, the four market-wide strategies and the LLM briefing."""
import pytest

from sandbox.agents import AltSeason, BTCRegime, CrossSectionalMomentum, DonchianBreakout, DualMomentum, make_agent
from sandbox.agents.llm import LLMAgent
from sandbox.portfolio.base import make_context
from sandbox.portfolio.risk import RegimeFilter
from sandbox.replay import ReplaySnapshot, run_backtest
from sandbox.research import liquid_symbols, relative_return, research
from sandbox.swarm import ClaudeAllocator, build_swarm
from sandbox.types import Candle, PortfolioView
from tests.test_agents_llm import FakeClient, reply
from tests.test_swarm_claude import shares
from tests.test_universe import T0, padded

D = 86_400_000


def series(symbol, prices, volume=1000.0):
    return [Candle(symbol, T0 + i * D, p, p * 1.01, p * 0.99, p, volume) for i, p in enumerate(prices)]


def path(start, daily, n):
    """n prices growing by `daily` (a fraction) per day."""
    return [start * (1 + daily) ** i for i in range(n)]


def ctx_for(candles, index=None, starts=None, symbols=None):
    symbols = tuple(symbols or candles)
    index = len(candles[symbols[0]]) - 1 if index is None else index
    snap = ReplaySnapshot(candles, symbols, index, 1.0, 365.0, starts)
    view = PortfolioView(cash=10_000.0, holdings={}, positions=(), equity=10_000.0)
    return make_context(snap, view, index)


# --- research -------------------------------------------------------------------------

def test_regimes():
    n = 260
    up, down = path(100, 0.003, n), path(100, -0.003, n)
    assert research(ctx_for({"BTC": series("BTC", up[:100])}).market, 1.0).regime == "unknown"
    risk_off = research(ctx_for({"BTC": series("BTC", down), "ALT": series("ALT", up)}).market, 1.0)
    assert risk_off.regime == "risk_off" and risk_off.anchor_trend < 0
    led = research(ctx_for({"BTC": series("BTC", up), "ALT": series("ALT", path(100, 0.001, n))}).market, 1.0)
    assert led.regime == "anchor_led" and led.others_beating_anchor == 0.0
    broad = research(ctx_for({"BTC": series("BTC", up), "ALT": series("ALT", path(100, 0.006, n))}).market, 1.0)
    assert broad.regime == "broad" and broad.others_beating_anchor == 1.0
    assert broad.breadth_50d == 1.0 and broad.breadth_200d == 1.0 and broad.others_vs_anchor_30d > 0
    assert broad.anchor_return_30d == pytest.approx(1.003 ** 30 - 1)
    text = broad.brief(lambda s: {"BTC": "ASSET_A"}.get(s, s))
    assert "Regime: broad" in text and "Anchor asset ASSET_A" in text and "100% of the other assets beat ASSET_A" in text


def test_relative_return_and_liquid_symbols():
    n = 40
    candles = {"BTC": series("BTC", path(100, 0.01, n), volume=1.0),
               "X": series("X", path(10, 0.02, n), volume=10.0),   # $ volume ~100-200 a day
               "Y": series("Y", path(10, 0.0, n), volume=1000.0)}  # $ volume 10,000 a day
    market = ctx_for(candles).market
    assert relative_return(market, "X", 1.0, 10) == pytest.approx(1.02 ** 10 / 1.01 ** 10 - 1)
    assert relative_return(market, "X", 1.0, 100) is None
    assert liquid_symbols(market, 1.0, 2) == ["BTC", "Y"]  # the anchor always comes first
    assert liquid_symbols(market, 1.0, 5) == ["BTC", "Y", "X"]


def test_regime_filter_overlay():
    up = {"BTC": series("BTC", path(100, 0.002, 220)), "X": series("X", path(1, 0.0, 220))}
    down = {"BTC": series("BTC", path(100, -0.002, 220)), "X": series("X", path(1, 0.0, 220))}
    f = RegimeFilter(200)
    assert f.apply({"BTC": 0.5, "X": 0.5}, ctx_for(up)) == {"BTC": 0.5, "X": 0.5}
    assert f.apply({"BTC": 0.5, "X": 0.5}, ctx_for(down)) == {"BTC": 0.0, "X": 0.0}
    assert f.apply({"BTC": 1.0}, ctx_for({"BTC": series("BTC", path(100, -0.01, 50))})) == {"BTC": 1.0}
    assert f.summary() == {"trend_days": 200, "risk_off_decisions": 1, "risk_on_decisions": 1}
    agent = make_agent("sma_trend:regime_days=200")
    assert agent.name == "SMATrend(regime_days=200)" and isinstance(agent.overlays[0], RegimeFilter)
    with pytest.raises(ValueError, match="regime_days"):
        RegimeFilter(1)


# --- strategies -----------------------------------------------------------------------

def test_btc_regime_holds_btc_and_strong_alts_only_in_an_uptrend():
    n = 220
    strong, weak = path(1, 0.01, n), path(1, -0.005, n)
    up = {"BTC": series("BTC", path(100, 0.002, n)), "S": series("S", strong), "W": series("W", weak)}
    w = BTCRegime().target_weights(ctx_for(up))
    assert w == pytest.approx({"BTC": 1 - 0.5 / 3, "S": 0.5 / 3, "W": 0.0})
    down = {**up, "BTC": series("BTC", path(100, -0.002, n))}
    assert BTCRegime().target_weights(ctx_for(down)) == {"BTC": 0.0, "S": 0.0, "W": 0.0}
    assert BTCRegime().target_weights(ctx_for({k: v[:150] for k, v in up.items()})) is None
    assert BTCRegime(anchor_weight=0.0, top_k=1).target_weights(ctx_for(up)) == pytest.approx(
        {"BTC": 0.0, "S": 1.0, "W": 0.0})


def test_alt_season_rotates_between_btc_and_the_leaders():
    n = 220
    btc = series("BTC", path(100, 0.002, n))
    season = {"BTC": btc, "A": series("A", path(1, 0.006, n)), "B": series("B", path(1, 0.004, n)),
              "C": series("C", path(1, 0.0, n))}
    w = AltSeason(top_k=2, threshold=0.6).target_weights(ctx_for(season))  # 2 of 3 beat BTC: 67%
    assert w == pytest.approx({"BTC": 0.0, "A": 0.5, "B": 0.5, "C": 0.0})
    assert AltSeason(top_k=2, threshold=0.7).target_weights(ctx_for(season))["BTC"] == 1.0  # not enough beat it
    assert AltSeason(top_k=4, threshold=0.6).target_weights(ctx_for(season)) == pytest.approx(
        {"BTC": 0.5, "A": 0.25, "B": 0.25, "C": 0.0})  # empty slots go to BTC
    bear = {**season, "BTC": series("BTC", path(100, -0.002, n))}
    assert set(AltSeason().target_weights(ctx_for(bear)).values()) == {0.0}
    assert AltSeason(trend_days=0).target_weights(ctx_for(bear))["A"] > 0  # filter off
    with pytest.raises(ValueError, match="threshold"):
        AltSeason(threshold=0)


def test_xs_momentum_ranks_holds_and_waits_out_its_holding_period():
    n = 60
    candles = {"BTC": series("BTC", path(100, 0.001, n)), "F": series("F", path(1, 0.02, n)),
               "M": series("M", path(1, 0.01, n)), "L": series("L", path(1, -0.01, n))}
    agent = CrossSectionalMomentum(top_k=2, inverse_vol=0)
    assert agent.target_weights(ctx_for(candles, index=40)) == {"BTC": 0.0, "F": 0.5, "M": 0.5, "L": 0.0}
    assert agent.target_weights(ctx_for(candles, index=45)) is None  # 5 days into a 7-day hold
    assert agent.target_weights(ctx_for(candles, index=47)) is not None
    calm = CrossSectionalMomentum(top_k=4).target_weights(ctx_for(candles, index=40))
    assert calm["L"] == 0.0 and sum(calm.values()) == pytest.approx(3 / 4)  # 3 winners out of 4 slots
    assert CrossSectionalMomentum().target_weights(ctx_for(candles, index=10)) is None


def test_breakout_enters_on_new_highs_and_exits_on_new_lows():
    flat = [10.0] * 25
    rally = flat + [11.0, 12.0, 13.0]
    agent = DonchianBreakout(entry_days=20, exit_days=5, max_positions=2)
    data = {"BTC": series("BTC", [100.0] * 40), "X": series("X", rally + [13.0] * 12)}
    assert agent.target_weights(ctx_for(data, index=24)) == {"BTC": 0.0, "X": 0.0}
    assert agent.target_weights(ctx_for(data, index=25))["X"] == 0.5
    fall = rally + [13.0, 12.0, 11.0, 10.0, 9.0, 8.0, 7.0]
    data["X"] = series("X", fall + [7.0] * (40 - len(fall)))
    assert agent.target_weights(ctx_for(data, index=29))["X"] == 0.5  # still above its 5-day low
    assert agent.target_weights(ctx_for(data, index=31))["X"] == 0.0  # closed below it


def test_breakout_fills_room_with_the_strongest():
    base = [10.0] * 25
    data = {"BTC": series("BTC", [100.0] * 26), "A": series("A", base + [11.0]), "B": series("B", base + [15.0]),
            "C": series("C", base + [12.0])}
    w = DonchianBreakout(max_positions=2).target_weights(ctx_for(data))
    assert w == {"BTC": 0.0, "A": 0.0, "B": 0.5, "C": 0.5}


def test_dual_momentum_skips_symbols_that_listed_recently():
    n = 40
    late, _ = padded("NEW", [1.0 + i for i in range(10)], 30, n)
    candles = {"BTC": series("BTC", path(100, 0.01, n)), "NEW": late}
    ctx = ctx_for(candles, starts={"BTC": 0, "NEW": 30})
    assert DualMomentum(top_k=1).target_weights(ctx) == {"BTC": 1.0, "NEW": 0.0}


# --- the LLM agent and allocator with a briefing, in a universe run ---------------------

def universe_candles(n=80, late=40):
    btc = series("BTC", path(100, 0.003, n))
    alt, mask = padded("ALT", path(10, 0.005, n - late), late, n)
    return {"BTC": btc, "ALT": alt}, {"BTC": [True] * n, "ALT": mask}


def test_llm_agent_gets_the_briefing_and_only_trading_assets():
    candles, listed = universe_candles()
    client = FakeClient(lambda req, n: reply({"ASSET_A": 0.5} if n < 3 else {"ASSET_A": 0.3, "ASSET_B": 0.3}))
    agent = LLMAgent(client=client, cache_dir=None, warmup_days=0, decide_every=20, brief=True)
    assert agent.name.endswith(",brief=1)")
    result = run_backtest(candles, [agent], bars_per_year=365, listed=listed, min_history_bars=5).agents[0]
    assert result.errors == []
    prompts = [c["messages"][0]["content"] for c in client.calls]
    enums = [c["output_config"]["format"]["schema"]["properties"]["allocations"]["items"]["properties"]["asset"]["enum"]
             for c in client.calls]
    assert enums[0] == ["ASSET_A"] and enums[-1] == ["ASSET_A", "ASSET_B"]  # ALT appears once it trades
    assert "Market research briefing" in prompts[0] and "Regime:" in prompts[0]
    assert "ASSET_B" not in prompts[0] and "ASSET_B" in prompts[-1]
    assert "or when it started trading" in prompts[-1]
    assert {f.symbol for f in result.fills} == {"BTC", "ALT"}


def test_llm_agent_has_no_briefing_unless_asked():
    candles, listed = universe_candles()
    client = FakeClient(lambda req, n: reply({"ASSET_A": 0.5}))
    run_backtest(candles, [LLMAgent(client=client, cache_dir=None, warmup_days=0, decide_every=20)],
                 bars_per_year=365, listed=listed)
    assert all("briefing" not in c["messages"][0]["content"] for c in client.calls)


def test_llm_allocator_briefing_and_late_listings():
    candles, listed = universe_candles(n=120, late=60)
    client = FakeClient(lambda req, n: shares({"DualMomentum": 1.0}))
    allocator = ClaudeAllocator(client=client, cache_dir=None, brief=True)
    swarm = build_swarm(allocator, ["dual_momentum"], allocate_every_days=10)
    result = run_backtest(candles, [swarm], bars_per_year=365, listed=listed, min_history_bars=5).agents[0]
    assert result.errors == []
    prompts = [c["messages"][0]["content"] for c in client.calls]
    assert all("Market research briefing" in p for p in prompts)
    assert '"ASSET_B"' not in prompts[0] and '"ASSET_B"' in prompts[-1]
