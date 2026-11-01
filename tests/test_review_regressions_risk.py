"""One test per bug found in the review of the risk layer, reproducing the original failure."""
import pytest

from sandbox import cli
from sandbox.agents import make_agent
from sandbox.agents.llm import LLMAgent
from sandbox.data import bars_per_year
from sandbox.portfolio import WeightStrategy
from sandbox.portfolio.risk import erc_solve
from sandbox.replay import run_backtest
from sandbox.types import FillKind
from tests.test_agents_llm import ApiError, FakeClient, reply, user_prompt
from tests.test_risk_integration import crash_path

BPY = bars_per_year("1h")
HOUR, DAY = 3_600_000, 86_400_000


class EqualWeight(WeightStrategy):
    def target_weights(self, ctx):
        return {s: 1 / len(ctx.market.symbols) for s in ctx.market.symbols}


def breaker_trip_and_buys(result, agent_summary):
    trips = next(o for o in agent_summary["overlays"] if o["type"] == "DrawdownBreaker")["trip_times"]
    buys = [f.time for f in result.fills if f.kind == FillKind.SPOT_BUY]
    return trips, buys


# 1 + 5. Breaker + turnover budget: forced sells don't use the budget, and re-entry is
# immediate once the cooldown ends (not up to a day later, not a year later).
def test_breaker_reentry_is_prompt_even_with_a_turnover_budget():
    agent = EqualWeight(max_drawdown=0.15, cooldown_days=7, max_turnover=2.0)
    result = run_backtest(crash_path(), [agent], bars_per_year=BPY).agents[0]
    trips, buys = breaker_trip_and_buys(result, agent.summary())
    assert len(trips) == 1 and len(buys) == 2  # initial buy, then re-entry
    reentry = buys[1]
    assert trips[0] + 7 * DAY < reentry <= trips[0] + 7 * DAY + 2 * HOUR
    assert result.errors == [] and result.rejections == []


# 2. The budget never blocks a sell-to-cash signal.
def test_turnover_budget_does_not_block_exits():
    class InThenOut(WeightStrategy):
        def target_weights(self, ctx):
            return {"X": 0.9} if ctx.bar_index < 30 else {}

    agent = InThenOut(rebalance_every=24, max_turnover=0.95)  # the first buy uses almost all of it
    result = run_backtest(crash_path(), [agent], bars_per_year=BPY).agents[0]
    kinds = [f.kind for f in result.fills]
    assert kinds == [FillKind.SPOT_BUY, FillKind.SPOT_SELL]


# 3. A disabled Claude agent keeps its drawdown breaker.
def test_breaker_still_protects_a_disabled_claude_agent():
    client = FakeClient(lambda req, n: reply({"ASSET_A": 0.95}) if n == 1 else ApiError(401))
    agent = LLMAgent(client=client, cache_dir=None, warmup_days=1, max_drawdown=0.15, cooldown_days=30)
    data = crash_path(n_before=60, n_after=60)
    result = run_backtest(data, [agent], bars_per_year=BPY).agents[0]
    # bought on Claude's first answer, then the breaker sold during the crash
    assert [f.kind for f in result.fills] == [FillKind.SPOT_BUY, FillKind.SPOT_SELL]


def test_claude_disabled_before_the_crash_still_sells():
    calls = []

    def answer(req, n):
        calls.append(n)
        return reply({"ASSET_A": 0.95}) if n == 1 else ApiError(401)

    agent = LLMAgent(client=FakeClient(answer), cache_dir=None, warmup_days=1, decide_every=2,
                     max_drawdown=0.15, cooldown_days=30)
    result = run_backtest(crash_path(n_before=60, n_after=60), [agent], bars_per_year=BPY).agents[0]
    assert result.extra["disabled"] and len(calls) == 2  # disabled well before the crash at bar 60
    assert [f.kind for f in result.fills] == [FillKind.SPOT_BUY, FillKind.SPOT_SELL]


# 4. A zero-day cooldown is described in the prompt instead of crashing every decision.
def test_claude_with_zero_cooldown_works():
    client = FakeClient(lambda req, n: reply({"ASSET_A": 0.5}))
    agent = LLMAgent(client=client, cache_dir=None, warmup_days=1, max_drawdown=0.2, cooldown_days=0)
    result = run_backtest(crash_path(n_before=60, n_after=60), [agent], bars_per_year=BPY).agents[0]
    assert result.errors == [] and client.calls
    assert "goes to cash for 0 days" in user_prompt(client.calls[0])


# 5 (Claude). After a cooldown, Claude is asked again right away.
def test_claude_reconsulted_as_soon_as_cooldown_ends():
    client = FakeClient(lambda req, n: reply({"ASSET_A": 0.9}))
    agent = LLMAgent(client=client, cache_dir=None, warmup_days=1, decide_every=24,
                     max_drawdown=0.15, cooldown_days=3)
    result = run_backtest(crash_path(), [agent], bars_per_year=BPY).agents[0]
    breaker = agent.overlays[0]
    trip = breaker.summary()["trip_times"][0]
    after = [d["time"] for d in result.extra["decisions"] if d["time"] > trip]
    assert after and trip + 3 * DAY <= after[0] <= trip + 3 * DAY + HOUR


# 6. Risk parity converges for highly correlated assets.
@pytest.mark.parametrize("rho", [0.95, 0.99, 0.999])
def test_erc_converges_for_highly_correlated_assets(rho):
    vols = [0.5, 1.0, 2.0, 0.8, 1.5]
    cov = [[vols[i] * vols[j] * (1 if i == j else rho) for j in range(5)] for i in range(5)]
    w, converged = erc_solve(cov)
    assert converged
    rc = [w[i] * sum(cov[i][j] * w[j] for j in range(5)) for i in range(5)]
    assert max(rc) / min(rc) == pytest.approx(1.0, abs=1e-8)


def test_erc_two_assets_is_exact_inverse_vol():
    w, converged = erc_solve([[1.0, 0.9999 * 2], [0.9999 * 2, 4.0]])
    assert converged and w == pytest.approx([2 / 3, 1 / 3])


# 7. cost_rate comes from the run, not a spec that would be silently overwritten.
def test_cost_rate_is_not_a_spec_parameter():
    with pytest.raises(ValueError, match="unknown parameter 'cost_rate'"):
        make_agent("sma_trend:cost_rate=0.5")


# 8. Bad settings are rejected even when their overlay is off.
@pytest.mark.parametrize("spec", [
    "risk_parity:risk_parity=2", "sma_trend:risk_parity=2", "sma_trend:vol_lookback_days=-5",
    "sma_trend:cooldown_days=-1", "risk_parity:risk_lookback_days=0.01",
])
def test_bad_weight_strategy_settings_rejected(spec):
    with pytest.raises(ValueError):
        make_agent(spec)


def test_risk_parity_half_is_rejected():
    with pytest.raises(ValueError, match="risk_parity must be 0 or 1"):
        EqualWeight(risk_parity=0.5)


@pytest.mark.parametrize("bad", [{"vol_lookback_days": 0}, {"cooldown_days": -1}, {"risk_lookback_days": 0.5}])
def test_bad_claude_risk_settings_rejected(bad):
    with pytest.raises(ValueError):
        LLMAgent(client=object(), **bad)
