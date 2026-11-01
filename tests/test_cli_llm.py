import json
from types import SimpleNamespace

import pytest

from sandbox import cli
from sandbox.agents.llm import LLMAgent
from sandbox.llm import ClaudeCaller
from tests.test_agents_llm import FakeClient, reply


@pytest.fixture
def fake_claude(monkeypatch):
    """Route every Claude call to a fake client, so these tests never reach the real API."""
    client = FakeClient(lambda req, n: reply({"ASSET_A": 0.4, "ASSET_B": 0.4, "ASSET_C": 0.1}))
    monkeypatch.setattr(ClaudeCaller, "_get_client", lambda self: client)
    return client


def args(**kw):
    base = dict(llm_model="claude-opus-5-5", llm_effort="medium", llm_cache="none", fee_bps=10.0, slippage_bps=5.0)
    return SimpleNamespace(**{**base, **kw})


def test_build_agent_parses_llm_params():
    a = cli.build_agent("llm:decide_every=12,max_calls=5,anonymize=0,warmup_days=2.5,rebalance_threshold=0.05", args())
    assert isinstance(a, LLMAgent)
    assert (a.decide_every, a.max_calls, a.anonymize, a.warmup_days, a.rebalance_threshold) == (12, 5, False, 2.5, 0.05)
    assert a.llm.cache.directory is None and a.cost_rate == pytest.approx(0.0015)
    assert a.name == "Claude(opus-5-5,every=12,warmup_days=2.5,rebalance_threshold=0.05,anonymize=0,max_calls=5)"
    assert cli.build_agent("buy_and_hold", args()).name == "BuyAndHold"


@pytest.mark.parametrize("spec", ["llm:bogus=1", "llm:decide_every", "llm:decide_every=x",
                                  "llm:anonymize=maybe", "llm:max_calls=1,max_calls=2", "llm:decide_every=0",
                                  "llm:warmup_days=nan", "llm:rebalance_threshold=inf"])
def test_build_agent_rejects_bad_llm_specs(spec):
    with pytest.raises(ValueError):
        cli.build_agent(spec, args())


def test_demo_with_llm_agent_reports_usage(fake_claude, tmp_path, capsys):
    out = tmp_path / "r.json"
    code = cli.main(["demo", "--bars", "400", "--agents", "buy_and_hold", "llm:decide_every=48",
                     "--llm-cache", str(tmp_path / "cache"), "--llm-effort", "low", "--out", str(out)])
    assert code == 0
    printed = capsys.readouterr().out
    assert "at most 200 Claude API calls" in printed
    assert "Claude(opus-5-5,every=48,effort=low)" in printed and "API calls" in printed and "cost ~$" in printed
    calls = len(fake_claude.calls)
    assert calls == 5 and fake_claude.calls[0]["output_config"]["effort"] == "low"
    result = json.loads(out.read_text())
    llm = next(a for a in result["agents"] if a["name"].startswith("Claude"))
    assert llm["extra"]["api_calls"] == calls and len(llm["extra"]["decisions"]) == calls

    # second run: everything comes from the cache
    cli.main(["demo", "--bars", "400", "--agents", "llm:decide_every=48", "--llm-cache", str(tmp_path / "cache"),
              "--llm-effort", "low"])
    assert len(fake_claude.calls) == calls
    assert f"0 API calls, {calls} cached" in capsys.readouterr().out


def test_missing_credentials_are_reported_cleanly(monkeypatch, capsys):
    def no_client(self):
        self.disabled = "could not create Claude client: no credentials"
        raise RuntimeError(self.disabled)

    monkeypatch.setattr(ClaudeCaller, "_get_client", no_client)
    assert cli.main(["demo", "--bars", "300", "--agents", "llm", "--llm-cache", "none"]) == 0
    printed = capsys.readouterr().out
    assert "stopped: could not create Claude client" in printed


def test_agents_command_mentions_llm(capsys):
    cli.main(["agents"])
    assert "llm" in capsys.readouterr().out


def test_llm_variants_can_share_a_leaderboard(fake_claude, capsys):
    code = cli.main(["demo", "--bars", "300", "--agents", "llm", "llm:anonymize=0", "--llm-cache", "none"])
    assert code == 0
    printed = capsys.readouterr().out
    assert "Claude(opus-5-5,every=24)" in printed and "Claude(opus-5-5,every=24,anonymize=0)" in printed
