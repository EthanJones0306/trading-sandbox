"""Risk overlays wired into the registry agents and the Claude agent."""
from types import SimpleNamespace

import pytest

from sandbox import cli
from sandbox.agents import RiskParity, SMATrend, VolTargetTrend, make_agent
from sandbox.agents.llm import LLMAgent
from sandbox.data import bars_per_year, generate_gbm
from sandbox.replay import run_backtest
from sandbox.types import Candle, FillKind
from tests.test_agents_llm import FakeClient, fixed, reply, user_prompt

BPY = bars_per_year("1h")
HOUR = 3_600_000


def mixed_vol(n=2000):
    """Two assets on the same clock: one calm (30%/yr), one wild (120%/yr)."""
    calm = generate_gbm(["CALM"], n, "1h", seed=1, annual_vol=0.3)["CALM"]
    wild = generate_gbm(["WILD"], n, "1h", seed=2, annual_vol=1.2)["WILD"]
    return {"CALM": calm, "WILD": wild}


def test_risk_parity_gives_the_calm_asset_more_weight():
    agent = RiskParity()
    result = run_backtest(mixed_vol(), [agent], bars_per_year=BPY).agents[0]
    assert result.errors == [] and result.rejections == []
    w = agent.last_targets
    assert w["CALM"] > 3 * w["WILD"]  # vol ratio is 4x, correlation ~0
    assert sum(w.values()) == pytest.approx(1.0)


def test_vol_target_trend_holds_less_than_plain_trend_in_wild_markets():
    data = generate_gbm(["AAA", "BBB"], 2500, "1h", seed=5, annual_drift=1.0, annual_vol=1.5)
    plain, targeted = SMATrend(), VolTargetTrend(target_vol=0.5)
    run_backtest(data, [plain, targeted], bars_per_year=BPY)
    assert plain.last_targets == {"AAA": 0.5, "BBB": 0.0}  # same trend signal for both...
    vt = targeted.summary()["overlays"][0]
    assert vt["type"] == "VolTarget" and vt["scaled_down"] > 0
    # ...but the targeted one is scaled so its estimated volatility hits 50%
    assert vt["last_vol"] * vt["last_scale"] == pytest.approx(0.5)
    assert targeted.last_targets["AAA"] == pytest.approx(0.5 * vt["last_scale"])
    assert vt["last_scale"] < 0.75


def test_registry_specs_accept_risk_settings():
    a = make_agent("dual_momentum:top_k=1,max_weight=0.5,max_drawdown=0.2")
    assert [type(o).__name__ for o in a.overlays] == ["DrawdownBreaker", "PositionCap"]


def test_cli_passes_run_costs_to_weight_strategies():
    args = SimpleNamespace(llm_model="claude-opus-5-5", llm_effort="medium", llm_cache="none",
                           fee_bps=20.0, slippage_bps=10.0)
    assert cli.build_agent("inverse_vol", args).cost_rate == pytest.approx(0.003)


# --- Claude agent ---------------------------------------------------------------

def test_claude_weights_are_capped_and_told_about_the_cap():
    client = FakeClient(fixed({"ASSET_A": 0.9, "ASSET_B": 0.1}))
    agent = LLMAgent(client=client, cache_dir=None, warmup_days=1, max_weight=0.3)
    result = run_backtest(generate_gbm(["X", "Y"], 60, "1h", seed=4), [agent], bars_per_year=BPY).agents[0]
    decision = result.extra["decisions"][0]
    assert decision["weights"]["X"] == 0.9  # what Claude asked for
    assert decision["after_risk_limits"] == {"X": 0.3, "Y": 0.1}  # what was traded toward
    assert "no asset above 30%" in user_prompt(client.calls[0])
    assert agent.name == "Claude(opus-5-5,every=24,warmup_days=1,max_weight=0.3)"


def test_claude_prompt_unchanged_without_risk_limits():
    client = FakeClient(fixed({"ASSET_A": 0.5}))
    run_backtest(generate_gbm(["X", "Y"], 60, "1h"), [LLMAgent(client=client, cache_dir=None, warmup_days=1)],
                 bars_per_year=BPY)
    assert "Risk limits" not in user_prompt(client.calls[0])  # keeps existing cached replies valid


def crash_path(n_before=60, n_after=400):
    """Flat, then a 40% drop over a few bars, then flat again."""
    t0, rows, price = 1_700_000_000_000, [], 100.0
    for i in range(n_before + n_after):
        if n_before <= i < n_before + 4:
            price *= 0.88
        rows.append(Candle("X", t0 + i * HOUR, price, price, price, price, 1.0))
    return {"X": rows}


def test_claude_drawdown_breaker_goes_to_cash_without_calling_claude():
    client = FakeClient(fixed({"ASSET_A": 0.95}))
    agent = LLMAgent(client=client, cache_dir=None, warmup_days=1, decide_every=24,
                     max_drawdown=0.15, cooldown_days=7)
    data = crash_path()
    result = run_backtest(data, [agent], bars_per_year=BPY).agents[0]
    sells = [f for f in result.fills if f.kind == FillKind.SPOT_SELL]
    assert sells, "the breaker should have sold"
    trip_time = sells[0].time  # breaker decided one bar earlier; sold at this open
    cooldown_end = trip_time - HOUR + 7 * 86_400_000
    assert sells[0].quantity == pytest.approx(result.fills[0].quantity)  # sold the whole position
    assert result.extra["decisions"], "Claude decided before the crash"
    # no Claude decisions and no buys during the 7-day cooldown
    assert [d for d in result.extra["decisions"] if trip_time - HOUR <= d["time"] < cooldown_end] == []
    assert [f for f in result.fills if f.kind == FillKind.SPOT_BUY and trip_time < f.time <= cooldown_end] == []
    # ...and Claude is consulted again once the cooldown is over
    assert any(d["time"] >= cooldown_end for d in result.extra["decisions"])


def test_cli_llm_spec_takes_risk_settings():
    args = SimpleNamespace(llm_model="claude-opus-5-5", llm_effort="medium", llm_cache="none",
                           fee_bps=10.0, slippage_bps=5.0)
    a = cli.build_agent("llm:max_weight=0.4,target_vol=0.5,max_drawdown=0.2,risk_parity=1", args)
    assert [type(o).__name__ for o in a.overlays] == ["DrawdownBreaker", "RiskParity", "VolTarget", "PositionCap"]
    for bad in ("llm:max_weight=nan", "llm:max_weight=1.5", "llm:max_drawdown=0"):
        with pytest.raises(ValueError):
            cli.build_agent(bad, args)
