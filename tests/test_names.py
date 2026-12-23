"""Plain-English names for the dashboard: runs, agents and swarm specialists."""
import pytest

from sandbox.agents import REGISTRY, make_agent
from sandbox.names import RUNS, agent_label, run_title


@pytest.mark.parametrize("raw, label", [
    ("NewsTrader", "AI news trader · long and short"),
    ("NewsTrader(allow_short=0)", "AI news trader · long only"),
    ("DualMomentum(lookback_days=252,top_k=3)", "Dual momentum (recent winners) · top 3 · 252-day lookback"),
    ("SMATrend(fast_days=50,slow_days=200)", "Trend filter (moving averages) · 50/200-day averages"),
    ("LeveredTrend(target_vol=0.15,allow_short=0,max_leverage=2)",
     "Leveraged trend · long only · 15% volatility target · up to 2x"),
    ("LeveragedHold(leverage=3)", "Leveraged buy and hold · 3x"),
    ("BasisTrade(min_apr=-10,exit_apr=-10)", "Basis trade (cash and carry) · always on, at any funding rate"),
    ("BasisTrade(min_apr=0.05)", "Basis trade (cash and carry) · enters above 5% a year"),
    ("Swarm(equal)", "Swarm · equal split"),
    ("Swarm(momentum,max_drawdown=0.2)", "Swarm · backs recent winners · 20% drawdown limit"),
    ("Swarm(groq+mistral)", "Swarm · AI manager (Groq, Mistral backup)"),
    ("Gemini(gemini-3.8-flash,every=24)", "AI trader · Gemini (gemini-3.8-flash) · decides every 24 bars"),
    ("DualMomentum(seed=7)", "Dual momentum (recent winners) · seed 7"),  # a setting with no wording of its own
])
def test_agent_labels(raw, label):
    assert agent_label(raw) == label


def test_unknown_names_are_left_alone():
    for raw in ("x", "winner", "DualMomentum(", "MyBot(size=2)"):
        assert agent_label(raw) == raw


def test_every_agent_has_its_own_label():
    raw = [make_agent(key).name for key in REGISTRY]
    labels = [agent_label(n) for n in raw]
    assert len(set(labels)) == len(raw)
    assert not set(labels) & set(raw)  # none falls through to the class name


def test_run_titles():
    assert run_title("live-news") == RUNS["live-news"]
    assert "Crypto" in run_title("live-news")[0] and "stocks" in run_title("live-stocks")[0]
    titles = [t for t, _ in RUNS.values()]
    assert len(set(titles)) == len(titles)
    assert run_title("live-my-test") == ("My test", None)  # a run nobody has named yet
    assert run_title("etf_check-2") == ("Etf check 2", None)
