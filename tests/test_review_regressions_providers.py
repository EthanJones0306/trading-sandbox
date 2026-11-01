"""One test per bug found in the review of the provider adapter, reproducing the original failure."""
import json

import pytest
import requests

from sandbox import cli
from sandbox.agents.llm import LLMAgent
from sandbox.data import bars_per_year, generate_gbm
from sandbox.llm import strip_fences
from sandbox.llm.openai_compat import MAX_FAILED_DECISIONS
from sandbox.replay import run_backtest
from sandbox.swarm import ClaudeAllocator, build_swarm
from tests.test_llm_providers import keys  # noqa: F401 (autouse fixture: fake keys in the environment)
from tests.test_llm_providers import SCHEMA, FakeResponse, FakeSession, caller, completion

BPY = bars_per_year("1h")


class RealHeaderCheck:
    """Builds the request the way requests does, so header validation really runs, but never sends it."""

    def post(self, url, json=None, headers=None, timeout=None):
        requests.Request("POST", url, json=json, headers=headers).prepare()
        raise AssertionError("must not get this far with a bad key")


# 1. A key with a stray CR/LF never ends up in results, issues or errors. Whitespace around the
# key is trimmed (next test); anything left inside it is rejected without echoing the key.
def test_key_with_control_characters_is_rejected_without_echoing_it(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "FAKE-SECRET\r\nabc123")
    data = generate_gbm(["X", "Y"], 60, "1h", seed=4)
    agent = LLMAgent(provider="gemini", client=RealHeaderCheck(), cache_dir=None, warmup_days=1)
    allocator = ClaudeAllocator(provider="gemini", client=RealHeaderCheck(), cache_dir=None)
    run = run_backtest(data, [agent, build_swarm(allocator, ["dual_momentum"])], bars_per_year=BPY)
    dumped = json.dumps(run.to_dict())
    assert "FAKE-SECRET" not in dumped
    assert agent.llm.disabled and "re-copy the key" in agent.llm.disabled
    assert allocator.llm.disabled and len(allocator.llm.issues) == 1  # stopped after the first try


def test_trailing_newline_in_key_is_trimmed(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "  good-key\n")
    c, session, _ = caller("gemini")
    c.ask("s", "p", SCHEMA)
    assert session.calls[0]["headers"]["Authorization"] == "Bearer good-key"


def test_unexpected_request_errors_are_sanitised(monkeypatch):
    def boom(n, body):
        return requests.exceptions.InvalidHeader("Invalid header: 'Bearer test-key-not-real-123'")
    c, _, _ = caller("gemini", responder=boom)
    with pytest.raises(RuntimeError) as err:
        c.ask("s", "p", SCHEMA)
    assert "test-key-not-real-123" not in str(err.value) and err.value.__cause__ is None
    assert "test-key-not-real-123" not in c.disabled


def test_error_bodies_are_scrubbed_of_the_key():
    c, _, _ = caller("gemini", responder=lambda n, b: FakeResponse(401, text="bad key test-key-not-real-123"))
    with pytest.raises(RuntimeError) as err:
        c.ask("s", "p", SCHEMA)
    assert "test-key-not-real-123" not in str(err.value) and "[key]" in c.disabled


# 2. A daily quota stops calls instead of sleeping for hours at every decision.
def test_daily_quota_stops_the_agent_quickly():
    session = FakeSession(lambda n, b: FakeResponse(429, headers={"Retry-After": "3600"}))
    slept = []
    agent = LLMAgent(provider="gemini", client=session, cache_dir=None, warmup_days=1)
    agent.llm._sleep = slept.append
    result = run_backtest(generate_gbm(["X", "Y"], 60 * 24, "1h"), [agent], bars_per_year=BPY).agents[0]
    assert len(session.calls) == 1 and slept == [] and len(result.errors) == 1
    assert "quota" in result.extra["disabled"]


def test_repeated_transient_failures_stop_after_a_few_decisions():
    session = FakeSession(lambda n, b: FakeResponse(503))
    agent = LLMAgent(provider="gemini", client=session, cache_dir=None, warmup_days=1)
    agent.llm._sleep = lambda s: None
    result = run_backtest(generate_gbm(["X", "Y"], 60 * 24, "1h"), [agent], bars_per_year=BPY).agents[0]
    assert len(result.errors) == MAX_FAILED_DECISIONS and "in a row" in result.extra["disabled"]
    assert len(session.calls) == MAX_FAILED_DECISIONS * 3  # each decision: 1 try + 2 retries


# 3. Other permanent 4xx errors stop calls too.
@pytest.mark.parametrize("status", [402, 413, 422])
def test_other_client_errors_disable(status):
    c, session, sleeps = caller("groq", responder=lambda n, b: FakeResponse(status, text="nope"))
    with pytest.raises(RuntimeError):
        c.ask("s", "p", SCHEMA)
    assert c.disabled and len(session.calls) == 1 and sleeps == []


# 4. Malformed 200 replies give a clean error.
@pytest.mark.parametrize("data", [[1, 2], {"choices": [None]}, {"choices": []}, {"choices": [{"message": 5}]},
                                  {"choices": [{"message": {"content": 7}}]}])
def test_malformed_replies_raise_cleanly(data):
    c, _, _ = caller(responder=lambda n, b: FakeResponse(200, data))
    with pytest.raises(RuntimeError, match="unexpected reply shape"):
        c.ask("s", "p", SCHEMA)


def test_bad_token_counts_are_ignored():
    def resp(n, b):
        r = completion()
        r._data["usage"] = {"prompt_tokens": "n/a", "completion_tokens": None}
        return r
    c, _, _ = caller(responder=resp)
    assert c.ask("s", "p", SCHEMA) is not None and c.input_tokens == 0


# 5. An empty reply is not cached as a valid answer.
def test_empty_reply_is_not_cached(tmp_path):
    c, _, _ = caller(cache_dir=tmp_path, responder=lambda n, b: completion(content=None))
    assert c.ask("s", "p", SCHEMA) is None and "stop_reason=empty" in c.issues[0]
    assert list(tmp_path.iterdir()) == []


# 6. Single-line fences are unwrapped, and the raw reply is what gets cached.
@pytest.mark.parametrize("raw", ['```{"x":1}```', '```json{"x":1}```', '```json\n{"x":1}\n```', '{"x":1}'])
def test_strip_fences(raw):
    assert strip_fences(raw) == '{"x":1}'


def test_cache_keeps_the_raw_reply(tmp_path):
    c, _, _ = caller(cache_dir=tmp_path, responder=lambda n, b: completion(content='```json{"x":1}```'))
    assert c.ask("s", "p", SCHEMA)["text"] == '{"x":1}'
    (cached,) = tmp_path.iterdir()
    assert json.loads(cached.read_text())["text"] == '```json{"x":1}```'


# 7. Default Claude runs record the model that was used.
def test_run_metadata_records_the_resolved_model(tmp_path, monkeypatch):
    out = tmp_path / "r.json"
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    cli.main(["demo", "--bars", "100", "--agents", "buy_and_hold", "--out", str(out)])
    assert json.loads(out.read_text())["run"]["llm_model"] == "claude-opus-5-5"


# 8. Effort is sent where supported and left out of names where it does nothing.
def test_effort_names_and_requests():
    groq = LLMAgent(provider="groq", effort="high", client=object(), cache_dir=None)
    mistral = LLMAgent(provider="mistral", effort="high", client=object(), cache_dir=None)
    assert "effort=high" in groq.name and "effort" not in mistral.name
    c, session, _ = caller("groq", effort="high")
    c.ask("s", "p", SCHEMA)
    assert session.calls[0]["json"]["reasoning_effort"] == "high"
    q, session_q, _ = caller("groq", model="qwen/qwen3.8-27b", effort="high")
    q.ask("s", "p", SCHEMA)
    assert "reasoning_effort" not in session_q.calls[0]["json"]  # only gpt-oss models take it on Groq


# Design notes from the review.
def test_groq_max_tokens_fits_the_free_tier_and_openrouter_requires_schema_support():
    g, session, _ = caller("groq")
    g.ask("s", "p", SCHEMA)
    assert session.calls[0]["json"]["max_tokens"] <= 4500
    o, session_o, _ = caller("openrouter", model="some/model:free")
    o.ask("s", "p", SCHEMA)
    assert session_o.calls[0]["json"]["provider"] == {"require_parameters": True}


def test_allocator_label_shows_non_default_models_and_issue_names_provider():
    a = ClaudeAllocator(provider="groq", model="qwen/qwen3.8-27b", client=object(), cache_dir=None)
    assert a.label == "groq:qwen/qwen3.8-27b"
    assert ClaudeAllocator(provider="groq", client=object(), cache_dir=None).label == "groq"


def test_read_timeouts_are_not_retried():
    c, session, sleeps = caller(responder=lambda n, b: requests.Timeout("slow"))
    with pytest.raises(RuntimeError, match="no reply within"):
        c.ask("s", "p", SCHEMA)
    assert len(session.calls) == 1 and sleeps == [] and c.disabled is None


# Live run, Gemini free tier: a 429 saying the quota is used up stops at once instead of retrying.
def test_quota_exhausted_429_stops_without_retrying():
    body = '[{"error": {"code": 429, "message": "You exceeded your current quota, please check your plan",\n "status": "RESOURCE_EXHAUSTED"}}]'
    c, session, sleeps = caller("gemini", responder=lambda n, b: FakeResponse(429, text=body))
    with pytest.raises(RuntimeError, match="quota used up"):
        c.ask("s", "p", SCHEMA)
    assert len(session.calls) == 1 and sleeps == [] and "\n" not in c.disabled


def test_burst_rate_limit_is_still_retried():
    c, session, sleeps = caller("gemini", responder=lambda n, b: FakeResponse(429, text="slow down") if n == 1 else completion())
    assert c.ask("s", "p", SCHEMA) is not None and len(session.calls) == 2


def test_gemini_timeout_allows_slow_free_tier_replies():
    from sandbox.llm import PROVIDERS
    assert PROVIDERS["gemini"].timeout >= 600
