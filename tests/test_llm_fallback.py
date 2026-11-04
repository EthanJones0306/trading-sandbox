"""Fallback provider chains: when one free provider runs out of quota or fails, the next answers.
A fake HTTP session stands in for every provider; nothing here sends a request anywhere."""
import json

import pytest

from sandbox import cli
from sandbox.agents.llm import LLMAgent
from sandbox.data import bars_per_year, generate_gbm
from sandbox.live import LiveConfig, new_config
from sandbox.live.config import default_llm
from sandbox.llm import FallbackCaller, make_caller, parse_fallbacks
from sandbox.llm.caller import OFFLINE_MISS
from sandbox.replay import run_backtest
from sandbox.swarm import ClaudeAllocator
from tests.test_agents_llm import reply
from tests.test_llm_providers import SCHEMA, SECRET, FakeResponse, FakeSession, completion

BPY = bars_per_year("1h")
MODELS = {"openai/gpt-oss-120b": "groq", "mistral-medium-latest": "mistral", "gemini-3.8-flash": "gemini"}
QUOTA = FakeResponse(429, text='{"error": {"status": "RESOURCE_EXHAUSTED", "message": "quota exceeded"}}')


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    for var in ("GEMINI_API_KEY", "MISTRAL_API_KEY", "GROQ_API_KEY"):
        monkeypatch.setenv(var, SECRET)


def routed(**behaviour):
    """A session whose reply depends on which provider (by model) is asked; logs the order."""
    log = []

    def respond(n, body):
        provider = MODELS[body["model"]]
        log.append(provider)
        result = behaviour.get(provider, "ok")
        if result == "ok":
            return completion(content=f'{{"x": "{provider}"}}', model=body["model"])
        return result(len([p for p in log if p == provider])) if callable(result) else result

    return FakeSession(respond), log


def chain(session, *fallbacks, provider="groq", cache_dir=None):
    return make_caller(provider, model=None, effort="medium", max_tokens=4000, use_fallbacks=False,
                       cache_dir=cache_dir, client=session, fallback_providers=list(fallbacks), json_mode="schema")


def answer(caller):
    r = caller.ask("s", "p", SCHEMA)
    return None if r is None else json.loads(r["text"])["x"]


# --- the chain ----------------------------------------------------------------------

def test_no_fallbacks_gives_a_plain_caller():
    session, _ = routed()
    assert not isinstance(chain(session), FallbackCaller)


def test_first_provider_answers_when_it_can():
    session, log = routed()
    c = chain(session, "mistral", "gemini")
    assert isinstance(c, FallbackCaller) and c.providers == ["groq", "mistral", "gemini"]
    assert c.model == "openai/gpt-oss-120b" and c.provider == "groq"
    assert answer(c) == "groq" and log == ["groq"] and c.issues == []


def test_quota_used_up_moves_to_the_next_provider_for_good():
    session, log = routed(groq=QUOTA)
    c = chain(session, "mistral", "gemini")
    assert answer(c) == "mistral"
    assert log == ["groq", "mistral"]
    assert c.callers[0].disabled and "quota" in c.callers[0].disabled and c.disabled is None
    assert any(i.startswith("groq failed") and "trying mistral" in i for i in c.issues)
    assert answer(c) == "mistral" and log == ["groq", "mistral", "mistral"]  # groq is not asked again


def test_missing_key_is_skipped_and_never_leaks(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY")
    session, log = routed()
    c = chain(session, "mistral")
    assert answer(c) == "mistral" and log == ["mistral"]
    assert "no API key for groq: set GROQ_API_KEY" in c.callers[0].disabled
    assert all(SECRET not in i for i in c.issues)


def test_a_passing_error_tries_the_next_provider_but_keeps_the_first():
    # 500s are retried by the provider itself, then raised without disabling it
    session, log = routed(groq=lambda n: FakeResponse(500, text="busy") if n <= 3 else completion(
        content='{"x": "groq"}', model="openai/gpt-oss-120b"))
    c = chain(session, "mistral")
    c.callers[0]._sleep = lambda s: None
    assert answer(c) == "mistral" and c.callers[0].disabled is None
    assert answer(c) == "groq"  # back on the first provider for the next decision


def test_no_usable_reply_hands_over():
    session, log = routed(groq=completion(content="", finish="length", model="openai/gpt-oss-120b"))
    c = chain(session, "mistral")
    assert answer(c) == "mistral" and log == ["groq", "mistral"]
    assert any("groq gave no usable reply; trying mistral" in i for i in c.issues)


def test_every_provider_stopped_raises_and_disables():
    session, log = routed(groq=QUOTA, mistral=FakeResponse(401, text="bad key"))
    c = chain(session, "mistral")
    with pytest.raises(Exception, match="401"):
        c.ask("s", "p", SCHEMA)
    assert c.disabled.startswith("every provider stopped") and "check the API key" in c.disabled


def test_saved_replies_from_any_provider_repeat_exactly(tmp_path):
    session, log = routed(groq=QUOTA)
    assert answer(chain(session, "mistral", cache_dir=tmp_path)) == "mistral"
    # Later groq has quota again, but the decision was mistral's: the re-run repeats it for free.
    session2, log2 = routed()
    again = chain(session2, "mistral", cache_dir=tmp_path)
    assert answer(again) == "mistral" and log2 == []
    assert again.usage()["cache_hits"] == 1 and again.usage()["api_calls"] == 0


def test_offline_replay_uses_the_cache_only(tmp_path):
    session, log = routed(groq=QUOTA)
    assert answer(chain(session, "mistral", cache_dir=tmp_path)) == "mistral"
    session2, log2 = routed()
    c = chain(session2, "mistral", cache_dir=tmp_path)
    c.offline = True
    assert all(x.offline for x in c.callers)
    assert answer(c) == "mistral"
    assert c.ask("s", "another prompt", SCHEMA) is None and log2 == [] and c.issues == [OFFLINE_MISS]


def test_usage_adds_up_across_providers():
    session, _ = routed(groq=QUOTA)
    c = chain(session, "mistral", "gemini")
    answer(c)
    u = c.usage()
    assert u["provider"] == "groq" and u["fallbacks"] == ["mistral", "gemini"]
    assert u["api_calls"] == 2 and u["input_tokens"] == 1200 and u["est_cost_usd"] is None
    assert u["served_by"] == {"mistral-medium-latest": 1}
    assert u["by_provider"]["groq"]["disabled"] and u["by_provider"]["mistral"]["api_calls"] == 1
    c.reset()
    assert c.usage()["api_calls"] == 0 and c.issues == [] and c.callers[0].disabled is None


# --- parsing and names -------------------------------------------------------------

def test_parse_fallbacks():
    assert parse_fallbacks(["mistral", "gemini=gemini-x", ("openrouter", "m:free")]) == [
        ("mistral", "mistral-medium-latest"), ("gemini", "gemini-x"), ("openrouter", "m:free")]
    assert parse_fallbacks(["openrouter=vendor/model:free"]) == [("openrouter", "vendor/model:free")]
    assert parse_fallbacks(["anthropic"]) == [("anthropic", "claude-opus-5-5")]
    for bad, msg in ((["nope"], "unknown"), (["openrouter"], "needs a model"),
                     (["groq", "groq=x"], "twice"), ([("groq",)], "bad fallback")):
        with pytest.raises(ValueError, match=msg):
            parse_fallbacks(bad)


def test_agent_and_swarm_names_show_the_chain():
    session, _ = routed()
    agent = LLMAgent(provider="groq", client=session, cache_dir=None, fallback_providers=["mistral", "gemini"])
    assert agent.name == "Groq(openai/gpt-oss-120b,every=24,fallback=mistral+gemini)"
    allocator = ClaudeAllocator(provider="groq", client=session, cache_dir=None, fallback_providers=["mistral"])
    assert allocator.label == "groq+mistral"


def test_llm_agent_backtest_keeps_trading_after_the_first_provider_runs_out():
    weights = reply({"ASSET_A": 0.5})
    calls = []

    def respond(n, body):
        provider = MODELS[body["model"]]
        calls.append(provider)
        if provider == "groq" and calls.count("groq") > 1:
            return QUOTA  # groq answers once, then its daily quota is gone
        return completion(content=weights, model=body["model"])

    agent = LLMAgent(provider="groq", client=FakeSession(respond), cache_dir=None, warmup_days=1,
                     fallback_providers=["mistral"])
    result = run_backtest(generate_gbm(["X", "Y"], 96, "1h", seed=4), [agent], bars_per_year=BPY).agents[0]
    assert result.errors == [] and result.fills
    assert result.extra["served_by"] == {"openai/gpt-oss-120b": 1, "mistral-medium-latest": 2}
    assert result.extra["by_provider"]["groq"]["disabled"]


# --- CLI and live sessions -----------------------------------------------------------

def test_cli_runs_a_chain_and_records_it(monkeypatch, tmp_path, capsys):
    session, log = routed(groq=QUOTA)
    monkeypatch.setattr("sandbox.llm.openai_compat.requests.Session", lambda: session)
    out = tmp_path / "r.json"
    code = cli.main(["demo", "--bars", "300", "--agents", "llm:warmup_days=1", "--llm-provider", "groq",
                     "--llm-fallback", "mistral", "gemini", "--llm-cache", "none", "--out", str(out)])
    assert code == 0
    assert "then mistral then gemini when it runs out" in capsys.readouterr().out
    saved = json.loads(out.read_text())
    assert saved["run"]["llm_fallbacks"] == ["mistral=mistral-medium-latest", "gemini=gemini-3.8-flash"]
    assert "mistral" in log and SECRET not in out.read_text()


def test_cli_rejects_a_fallback_that_repeats_the_main_provider(capsys):
    code = cli.main(["demo", "--bars", "300", "--agents", "llm", "--llm-provider", "groq",
                     "--llm-fallback", "groq", "--llm-cache", "none"])
    assert code == 2 and "repeats the main provider" in capsys.readouterr().err


def live_config(llm):
    return new_config("s", symbols=["BTCUSDT"], interval="1h", agents=["llm"], now_ms=1_793_764_800_000, llm=llm)


def test_live_config_stores_fallbacks_and_old_sessions_still_load():
    llm = {**default_llm("groq"), "fallbacks": [["mistral", "mistral-medium-latest"]]}
    c = live_config(llm)
    assert LiveConfig.from_dict(c.to_dict()) == c
    assert c.args().llm_fallback == ["mistral=mistral-medium-latest"]
    old = live_config(default_llm("gemini"))  # saved before fallbacks existed
    assert "fallbacks" not in old.to_dict()["llm"] and old.args().llm_fallback == []
    for bad, msg in (([["nope", "x"]], "unknown"), ([["mistral"]], "pairs"), ([["groq", "m"]], "main provider")):
        with pytest.raises(ValueError, match=msg):
            live_config({**default_llm("groq"), "fallbacks": bad})
