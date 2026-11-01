"""One test per bug found in the review of the swarm, reproducing the original failure."""
import json

import pytest

from sandbox import cli
from sandbox.data import bars_per_year
from sandbox.portfolio import WeightStrategy
from sandbox.replay import run_backtest
from sandbox.swarm import ClaudeAllocator, EqualAllocator, Swarm
from tests.test_agents_llm import FakeClient, user_prompt
from tests.test_risk_integration import crash_path
from tests.test_swarm_claude import candles, claude_swarm, shares

BPY = bars_per_year("1h")


class Fixed(WeightStrategy):
    def __init__(self, weight, **kwargs):
        super().__init__(**kwargs)
        self.weight = weight

    def target_weights(self, ctx):
        return {"X": self.weight}


def run_swarm(**kw):
    swarm = Swarm([Fixed(1.0, name="all_in"), Fixed(0.5, name="half")], EqualAllocator(), **kw)
    result = run_backtest(crash_path(n_before=60, n_after=500), [swarm], bars_per_year=BPY).agents[0]
    return swarm, result


# 1. The swarm's own breaker must not distort its specialists' records.
def test_swarm_breaker_does_not_change_specialist_records():
    plain, _ = run_swarm()
    guarded, result = run_swarm(max_drawdown=0.15, cooldown_days=7)
    trips = next(o for o in result.extra["overlays"] if o["type"] == "DrawdownBreaker")["trips"]
    assert trips >= 1  # the breaker really did hold cash for a while
    assert [r.to_dict() for r in guarded.reports()] == [r.to_dict() for r in plain.reports()]
    assert [b.equity for b in guarded.books] == [b.equity for b in plain.books]


# 2. The Claude allocator records, replays and is told about what the swarm applied.
def test_claude_sees_the_capped_allocation_and_the_cap():
    client = FakeClient(lambda req, n: shares({"DualMomentum": 0.8, "MACDTrend": 0.2}))
    swarm = claude_swarm(client, max_specialist=0.3, max_drawdown=0.2)
    result = run_backtest(candles(30), [swarm], bars_per_year=BPY).agents[0]
    first = result.extra["allocator"]["decisions"][0]
    assert first["requested"] == {"DualMomentum": 0.8, "MACDTrend": 0.2}
    assert first["allocation"] == {"DualMomentum": 0.3, "MACDTrend": 0.2} == result.extra["allocations"][0]["allocation"]
    second_prompt = user_prompt(client.calls[1])
    assert '"DualMomentum": 0.3' in second_prompt and '"DualMomentum": 0.8' not in second_prompt
    assert "no specialist above 30% of capital" in second_prompt
    assert "after a 20% drawdown the portfolio goes to cash for 7 days" in second_prompt
    json.dumps(result.extra, allow_nan=False)


def test_claude_prompt_has_no_limits_line_without_limits():
    client = FakeClient(lambda req, n: shares({"DualMomentum": 0.5}))
    run_backtest(candles(10), [claude_swarm(client)], bars_per_year=BPY)
    assert "Limits applied" not in user_prompt(client.calls[0])


# 3. A specialist that isn't a weight strategy gives a clean CLI error.
def test_cli_rejects_non_weight_specialists_cleanly(capsys):
    assert cli.main(["demo", "--bars", "300", "--agents", "swarm", "--swarm-specialists", "buy_and_hold"]) == 2
    assert "weight strategies" in capsys.readouterr().err


# 4. Costs too high for the shadow books are rejected up front, not mid-run.
def test_cli_rejects_swarm_costs_the_shadow_books_cannot_handle(capsys):
    code = cli.main(["demo", "--bars", "300", "--agents", "swarm", "--fee-bps", "4000", "--slippage-bps", "1000"])
    assert code == 2 and "below 5000" in capsys.readouterr().err


def test_cli_swarm_books_use_the_run_costs():
    from types import SimpleNamespace
    args = SimpleNamespace(llm_model="claude-opus-5-5", llm_effort="medium", llm_cache="none",
                           fee_bps=30.0, slippage_bps=20.0, swarm_specialists=["dual_momentum"])
    swarm = cli.build_agent("swarm", args)
    assert swarm.cost_rate == pytest.approx(0.005)
    assert all(b.cost_rate == pytest.approx(0.005) for b in swarm.books)
    swarm.on_start(("A",))
    assert all(b.cost_rate == pytest.approx(0.005) for b in swarm.books)
