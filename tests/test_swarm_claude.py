"""Claude allocator tests. A fake client stands in for Claude; nothing here touches the network."""
import json
import re
from types import SimpleNamespace

import pytest

from sandbox import cli
from sandbox.data import bars_per_year, generate_gbm
from sandbox.llm import ClaudeCaller
from sandbox.replay import run_backtest
from sandbox.swarm import ClaudeAllocator, build_swarm
from tests.test_agents_llm import ApiError, FakeClient, response, user_prompt

BPY = bars_per_year("1h")
DAY = 86_400_000
SPECS = ["dual_momentum", "macd_trend"]  # names: DualMomentum, MACDTrend


def shares(mapping, rationale="mix"):
    return json.dumps({"rationale": rationale,
                       "allocations": [{"specialist": k, "weight": v} for k, v in mapping.items()]})


def candles(days=60, seed=3):
    return generate_gbm(["BTCUSDT", "ETHUSDT"], days * 24, "1h", seed=seed,
                        start_price={"BTCUSDT": 43_210.0, "ETHUSDT": 2_345.0})


def claude_swarm(client, specs=SPECS, **kw):
    allocator = ClaudeAllocator(client=client, cache_dir=kw.pop("cache_dir", None), max_calls=kw.pop("max_calls", 200))
    return build_swarm(allocator, specs, **kw)


def fixed(mapping):
    return lambda req, n: shares(mapping)


def test_allocates_weekly_from_the_first_decision():
    client = FakeClient(fixed({"DualMomentum": 0.6, "MACDTrend": 0.4}))
    swarm = claude_swarm(client)
    result = run_backtest(candles(60), [swarm], bars_per_year=BPY).agents[0]
    times = [d["time"] for d in result.extra["allocator"]["decisions"]]
    assert len(client.calls) == len(times) == 9  # day 0 (bar 1), then every 7 days up to day 56
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert gaps[0] == 7 * DAY - 3_600_000 and all(g == 7 * DAY for g in gaps[1:])  # bar 1, then bar 168, ...
    assert result.errors == [] and result.rejections == []


def test_request_shape_and_schema():
    client = FakeClient(fixed({"DualMomentum": 1.0}))
    run_backtest(candles(10), [claude_swarm(client)], bars_per_year=BPY)
    req = client.calls[0]
    assert req["model"] == "claude-opus-5-5" and req["fallbacks"] == "default"
    schema = req["output_config"]["format"]["schema"]
    assert schema["properties"]["allocations"]["items"]["properties"]["specialist"]["enum"] == ["DualMomentum", "MACDTrend"]
    assert "allocate capital across trading strategies" in req["system"]


def test_prompt_is_anonymized_and_lists_specialists():
    client = FakeClient(fixed({"DualMomentum": 0.5}))
    run_backtest(candles(40), [claude_swarm(client)], bars_per_year=BPY)
    for req in client.calls:
        text = user_prompt(req) + req["system"]
        for leak in ("BTC", "ETH", "USDT"):
            assert leak not in text
        assert re.findall(r"(?<![\d.])\d{4,}", text) == []  # no real price levels or years
        assert "DualMomentum" in text and "MACDTrend" in text and "ASSET_A" in text
    later = user_prompt(client.calls[-1])
    assert '"days_live"' in later and "Your recent allocations" in later and '"rationale": "mix"' in later


def test_claude_shares_drive_the_combined_weights():
    client = FakeClient(fixed({"DualMomentum": 0.6, "MACDTrend": 0.4}))
    swarm = claude_swarm(client)
    run_backtest(candles(60), [swarm], bars_per_year=BPY)
    assert swarm.allocation == {"DualMomentum": 0.6, "MACDTrend": 0.4}
    dm, macd = swarm.specialists
    expected = {s: 0.6 * dm.last_targets[s] + 0.4 * macd.last_targets[s] for s in dm.last_targets}
    assert swarm.last_targets == pytest.approx(expected)


def test_decisions_record_the_reports_claude_saw():
    client = FakeClient(fixed({"DualMomentum": 1.0}))
    result = run_backtest(candles(20), [claude_swarm(client)], bars_per_year=BPY).agents[0]
    first = result.extra["allocator"]["decisions"][0]
    assert [r["name"] for r in first["reports"]] == ["DualMomentum", "MACDTrend"]
    assert first["allocation"] == {"DualMomentum": 1.0, "MACDTrend": 0.0} and first["source"] == "api"
    json.dumps(result.extra, allow_nan=False)


def test_cache_makes_reruns_free_and_identical(tmp_path):
    data = candles(40)
    r1 = run_backtest(data, [claude_swarm(FakeClient(fixed({"DualMomentum": 0.7})), cache_dir=tmp_path)],
                      bars_per_year=BPY).agents[0]
    c2 = FakeClient(lambda req, n: pytest.fail("a re-run must not call the API"))
    r2 = run_backtest(data, [claude_swarm(c2, cache_dir=tmp_path)], bars_per_year=BPY).agents[0]
    assert r1.fills == r2.fills and r1.equity_curve == r2.equity_curve
    assert r2.extra["allocator"]["api_calls"] == 0 and r2.extra["allocator"]["cache_hits"] == 6


def test_max_calls_keeps_the_last_allocation():
    client = FakeClient(lambda req, n: shares({"DualMomentum": 0.2 * n}))
    swarm = claude_swarm(client, max_calls=2)
    result = run_backtest(candles(60), [swarm], bars_per_year=BPY).agents[0]
    assert len(client.calls) == 2 and swarm.allocation["DualMomentum"] == pytest.approx(0.4)
    assert any("max_calls=2" in i for i in result.extra["allocator"]["issues"])


def test_errors_keep_the_last_allocation_and_the_swarm_keeps_trading():
    client = FakeClient(lambda req, n: shares({"DualMomentum": 0.8}) if n == 1 else ApiError(529))
    swarm = claude_swarm(client)
    result = run_backtest(candles(60), [swarm], bars_per_year=BPY).agents[0]
    assert len(client.calls) == 9  # transient errors retried at each weekly point
    assert swarm.allocation["DualMomentum"] == 0.8
    assert result.errors == []  # handled inside the allocator, recorded as issues
    assert sum("Claude call failed" in i for i in result.extra["allocator"]["issues"]) == 8


def test_persistent_errors_stop_calling_claude():
    client = FakeClient(lambda req, n: shares({"MACDTrend": 0.5}) if n == 1 else ApiError(401))
    swarm = claude_swarm(client)
    result = run_backtest(candles(60), [swarm], bars_per_year=BPY).agents[0]
    assert len(client.calls) == 2 and "401" in result.extra["allocator"]["disabled"]
    assert swarm.allocation["MACDTrend"] == 0.5  # still trading the last allocation


@pytest.mark.parametrize("stop", ["refusal", "max_tokens"])
def test_unusable_replies_keep_the_previous_allocation(stop):
    client = FakeClient(lambda req, n: shares({"DualMomentum": 0.5}) if n == 1 else response("", stop_reason=stop))
    swarm = claude_swarm(client)
    run_backtest(candles(30), [swarm], bars_per_year=BPY)
    assert swarm.allocation["DualMomentum"] == 0.5


def test_bad_reply_is_cleaned():
    client = FakeClient(lambda req, n: shares({"DualMomentum": 3, "Nope": 0.5}))
    swarm = claude_swarm(client)
    result = run_backtest(candles(10), [swarm], bars_per_year=BPY).agents[0]
    assert swarm.allocation == {"DualMomentum": 1.0, "MACDTrend": 0.0}
    issues = " ".join(result.extra["allocator"]["issues"])
    assert "Nope" in issues and "clipped" in issues


def test_prompts_use_no_future_data():
    full, short = candles(50), {s: v[:30 * 24] for s, v in candles(50).items()}
    c_full, c_short = FakeClient(fixed({"DualMomentum": 0.5})), FakeClient(fixed({"DualMomentum": 0.5}))
    run_backtest(full, [claude_swarm(c_full)], bars_per_year=BPY)
    run_backtest(short, [claude_swarm(c_short)], bars_per_year=BPY)
    assert len(c_short.calls) >= 4
    assert c_full.calls[:len(c_short.calls)] == c_short.calls


def test_same_swarm_instance_runs_twice_identically():
    client = FakeClient(fixed({"DualMomentum": 0.5, "MACDTrend": 0.5}))
    swarm = claude_swarm(client)
    first = run_backtest(candles(30), [swarm], bars_per_year=BPY).agents[0]
    second = run_backtest(candles(30), [swarm], bars_per_year=BPY).agents[0]
    assert first.fills == second.fills and second.extra["allocator"]["api_calls"] == first.extra["allocator"]["api_calls"]


# --- CLI ---------------------------------------------------------------------

def args(**kw):
    base = dict(llm_model="claude-opus-5-5", llm_effort="medium", llm_cache="none", fee_bps=20.0,
                slippage_bps=10.0, swarm_specialists=None)
    return SimpleNamespace(**{**base, **kw})


def test_cli_builds_swarms():
    s = cli.build_agent("swarm", args())
    assert s.name == "Swarm(equal)" and len(s.specialists) == 8 and s.cost_rate == pytest.approx(0.003)
    m = cli.build_agent("swarm:allocator=momentum,top_k=2,max_drawdown=0.2", args(swarm_specialists=SPECS))
    assert m.name == "Swarm(momentum,top_k=2,max_drawdown=0.2)" and m.allocator.top_k == 2
    assert [o.__class__.__name__ for o in m.overlays] == ["DrawdownBreaker"]
    c = cli.build_agent("swarm:allocator=claude,allocate_every_days=1,max_calls=50", args())
    assert c.name == "Swarm(claude,max_calls=50,allocate_every_days=1)"
    assert isinstance(c.allocator, ClaudeAllocator) and c.allocator.max_calls == 50
    assert c.allocator.cost_rate == pytest.approx(0.003)


@pytest.mark.parametrize("spec", ["swarm:allocator=magic", "swarm:top_k=2", "swarm:allocator=claude,top_k=2",
                                  "swarm:max_calls=5", "swarm:bogus=1", "swarm:allocate_every_days=0",
                                  "swarm:max_specialist=1.5", "swarm:allocate_every_days=nan"])
def test_cli_rejects_bad_swarm_specs(spec):
    with pytest.raises(ValueError):
        cli.build_agent(spec, args())


def test_cli_demo_with_claude_swarm_reports_usage(monkeypatch, capsys):
    client = FakeClient(fixed({"DualMomentum": 0.5, "MACDTrend": 0.5}))
    monkeypatch.setattr(ClaudeCaller, "_get_client", lambda self: client)
    code = cli.main(["demo", "--bars", "720", "--agents", "swarm:allocator=claude", "swarm:allocator=equal",
                     "--swarm-specialists", *SPECS, "--llm-cache", "none"])
    assert code == 0
    printed = capsys.readouterr().out
    assert "Swarm(claude): at most 200 Claude API calls" in printed
    assert "Swarm(claude): 5 decisions, 5 API calls" in printed and "Swarm(equal)" in printed
