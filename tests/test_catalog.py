"""Plain-English overviews of agent specs for the dashboard."""
import pytest

from sandbox.agents import REGISTRY
from sandbox.agents.catalog import OVERVIEWS, PARAM_HELP, explain, make_agent


def test_every_agent_has_an_overview_and_explains_with_defaults():
    assert set(OVERVIEWS) == set(REGISTRY) | {"swarm", "llm"}
    for key in REGISTRY:
        e = explain(key)
        assert e["title"] and e["rule"].endswith(".") and e["idea"] and e["settings"] == []


def test_settings_fill_in_the_rule_and_are_explained():
    e = explain("vol_target_trend:fast_days=50,slow_days=200,target_vol=0.2")
    assert "50-day average is above its 200-day average" in e["rule"] and "20% yearly volatility" in e["rule"]
    assert all(s["help"] for s in e["settings"])
    assert "below its 200-day average" in explain("xs_momentum:regime_days=200")["rule"]
    assert "20% fall" in explain("dual_momentum:max_drawdown=0.2")["rule"]


def test_every_setting_of_every_agent_has_help():
    import inspect

    for key, cls in REGISTRY.items():
        agent = make_agent(key)
        names = [p for p in inspect.signature(type(agent)).parameters if p not in ("name", "kwargs", "overlays")]
        missing = [n for n in names if n not in PARAM_HELP]
        assert not missing, (key, missing)


def test_swarm_and_llm_specs():
    swarm = explain("swarm:allocator=momentum,allocate_every_days=7")
    assert swarm["kind"] == "swarm" and "momentum" in swarm["rule"]
    assert explain("swarm")["rule"].startswith("Allocator: equal")
    llm = explain("llm:brief=1")
    assert llm["kind"] == "llm" and llm["settings"][0]["help"].startswith("1 = the AI also gets")


@pytest.mark.parametrize("spec", ["nope", "dual_momentum:top_k", "dual_momentum:bogus=1", "swarm:allocator=x"])
def test_bad_specs(spec):
    with pytest.raises(ValueError):
        explain(spec)


def test_news_trader_says_whether_it_shorts():
    from sandbox.agents.catalog import explain

    both, longs = explain("news_trader"), explain("news_trader:allow_short=0")
    assert both["title"] == "AI news trader" and both["rule"].startswith("Long and short")
    assert longs["title"] == "AI news trader (long only)"
    assert longs["rule"].startswith("Long only") and "ignores its short calls" in longs["rule"]
    assert "30%" in longs["rule"] and "8%" in longs["rule"]  # built from the actual settings
    assert explain("news_trader:allow_short=0,stop_loss=0.1")["rule"].count("10%") == 1
    (setting,) = longs["settings"]
    assert "long only" in setting["help"] and "downtrend" not in setting["help"]
    assert "downtrends" in explain("levered_trend:allow_short=0")["settings"][0]["help"]  # others unchanged
