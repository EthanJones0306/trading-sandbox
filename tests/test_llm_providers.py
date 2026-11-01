"""OpenAI-compatible providers (Gemini, Mistral, Groq, OpenRouter, Ollama). A fake HTTP session stands
in for the network; nothing here sends a request anywhere."""
import json

import pytest
import requests

from sandbox import cli
from sandbox.agents.llm import LLMAgent
from sandbox.data import bars_per_year, generate_gbm
from sandbox.llm import OpenAICompatibleCaller
from sandbox.replay import run_backtest
from sandbox.swarm import ClaudeAllocator, build_swarm
from tests.test_agents_llm import FakeClient, reply
from tests.test_swarm_claude import shares

BPY = bars_per_year("1h")
SCHEMA = {"type": "object", "properties": {"x": {"type": "number"}}, "required": ["x"], "additionalProperties": False}
SECRET = "test-key-not-real-123"


class FakeResponse:
    def __init__(self, status=200, data=None, headers=None, text=""):
        self.status_code, self._data, self.headers, self.text = status, data, headers or {}, text

    def json(self):
        if self._data is None:
            raise ValueError("no json")
        return self._data


def completion(content='{"x": 1}', finish="stop", model="served-model", refusal=None):
    return FakeResponse(200, {
        "model": model,
        "choices": [{"finish_reason": finish, "message": {"role": "assistant", "content": content, "refusal": refusal}}],
        "usage": {"prompt_tokens": 1200, "completion_tokens": 300},
    })


class FakeSession:
    def __init__(self, responder):
        self.responder, self.calls = responder, []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json, "headers": headers, "timeout": timeout})
        result = self.responder(len(self.calls), json)
        if isinstance(result, Exception):
            raise result
        return result


def caller(provider="gemini", responder=lambda n, body: completion(), **kw):
    session = FakeSession(responder)
    sleeps = []
    c = OpenAICompatibleCaller(provider=provider, model=kw.pop("model", None), effort=kw.pop("effort", "medium"),
                               max_tokens=4000, cache_dir=kw.pop("cache_dir", None), session=session,
                               sleep=sleeps.append, **kw)
    return c, session, sleeps


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    for var in ("GEMINI_API_KEY", "MISTRAL_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.setenv(var, SECRET)


# --- requests -------------------------------------------------------------------

def test_gemini_request_shape():
    c, session, _ = caller("gemini", effort="xhigh")
    assert c.ask("be brief", "decide", SCHEMA)["text"] == '{"x": 1}'
    call = session.calls[0]
    assert call["url"] == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    assert call["headers"]["Authorization"] == f"Bearer {SECRET}"
    body = call["json"]
    assert body["model"] == "gemini-3.8-flash" and body["max_tokens"] == 4000
    assert body["messages"] == [{"role": "system", "content": "be brief"}, {"role": "user", "content": "decide"}]
    assert body["response_format"] == {"type": "json_schema",
                                       "json_schema": {"name": "decision", "strict": True, "schema": SCHEMA}}
    assert body["reasoning_effort"] == "high"  # xhigh maps to Gemini's highest


@pytest.mark.parametrize("provider, url, model, effort", [
    ("mistral", "https://api.mistral.ai/v1/chat/completions", "mistral-medium-latest", None),
    ("groq", "https://api.groq.com/openai/v1/chat/completions", "openai/gpt-oss-120b", "medium"),
])
def test_other_providers_defaults(provider, url, model, effort):
    c, session, _ = caller(provider)
    c.ask("s", "p", SCHEMA)
    assert session.calls[0]["url"] == url and session.calls[0]["json"]["model"] == model
    assert session.calls[0]["json"].get("reasoning_effort") == effort


def test_ollama_needs_no_key_and_is_free(monkeypatch):
    c, session, _ = caller("ollama")
    c.ask("s", "p", SCHEMA)
    assert session.calls[0]["url"] == "http://localhost:11434/v1/chat/completions"
    assert "Authorization" not in session.calls[0]["headers"]
    assert c.usage()["est_cost_usd"] == 0.0


def test_openrouter_needs_a_model_and_base_url_override_works():
    with pytest.raises(ValueError, match="explicit model"):
        caller("openrouter")
    c, session, _ = caller("openrouter", model="some/model:free", base_url="https://example.test/v1/")
    c.ask("s", "p", SCHEMA)
    assert session.calls[0]["url"] == "https://example.test/v1/chat/completions"


def test_json_object_mode_puts_the_schema_in_the_system_prompt():
    c, session, _ = caller("groq", json_mode="object")
    c.ask("rules", "p", SCHEMA)
    body = session.calls[0]["json"]
    assert body["response_format"] == {"type": "json_object"}
    assert body["messages"][0]["content"].startswith("rules\n\nReply with only a JSON object")
    assert json.dumps(SCHEMA, separators=(",", ":")) in body["messages"][0]["content"]


def test_validation():
    for bad in ({"provider": "nope"}, {"effort": "huge"}, {"json_mode": "xml"}):
        with pytest.raises(ValueError):
            caller(**{"provider": "gemini", **bad})


# --- replies --------------------------------------------------------------------

@pytest.mark.parametrize("finish, refusal, expected", [
    ("length", None, "max_tokens"), ("content_filter", None, "refusal"), ("stop", "I can't", "refusal"),
])
def test_unusable_finishes_hold(finish, refusal, expected):
    c, _, _ = caller(responder=lambda n, body: completion(finish=finish, refusal=refusal))
    assert c.ask("s", "p", SCHEMA) is None
    assert c.issues == [f"no decision: stop_reason={expected}; holding"]


def test_code_fences_are_stripped_and_usage_counted():
    c, _, _ = caller(responder=lambda n, body: completion(content='```json\n{"x": 2}\n```'))
    assert c.ask("s", "p", SCHEMA)["text"] == '{"x": 2}'
    assert c.usage() == {"provider": "gemini", "api_calls": 1, "cache_hits": 0, "input_tokens": 1200, "output_tokens": 300,
                         "est_cost_usd": None, "served_by": {"served-model": 1}}


def test_cache_hits_and_keys_differ_by_provider(tmp_path):
    a, session_a, _ = caller("gemini", cache_dir=tmp_path, model="m")
    a.ask("s", "p", SCHEMA)
    a2, session_a2, _ = caller("gemini", cache_dir=tmp_path, model="m")
    assert a2.ask("s", "p", SCHEMA)["source"] == "cache" and session_a2.calls == []
    b, session_b, _ = caller("mistral", cache_dir=tmp_path, model="m")
    assert b.ask("s", "p", SCHEMA)["source"] == "api" and len(session_b.calls) == 1
    for f in tmp_path.iterdir():  # the key is never written to disk
        assert SECRET not in f.read_text()


# --- errors ---------------------------------------------------------------------

def test_missing_key_disables_without_calling(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY")
    c, session, _ = caller("gemini")
    with pytest.raises(RuntimeError, match="set GEMINI_API_KEY"):
        c.ask("s", "p", SCHEMA)
    assert session.calls == [] and c.api_calls == 0 and "GEMINI_API_KEY" in c.disabled


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_persistent_errors_disable(status):
    c, session, sleeps = caller(responder=lambda n, body: FakeResponse(status, text="bad thing"))
    with pytest.raises(RuntimeError, match=f"API error {status}"):
        c.ask("s", "p", SCHEMA)
    assert len(session.calls) == 1 and sleeps == [] and c.api_calls == 1 and str(status) in c.disabled


def test_rate_limit_retried_with_retry_after():
    c, session, sleeps = caller(responder=lambda n, body: FakeResponse(429, headers={"Retry-After": "3"})
                                if n == 1 else completion())
    assert c.ask("s", "p", SCHEMA)["text"] == '{"x": 1}'
    assert sleeps == [3.0] and len(session.calls) == 2 and c.api_calls == 1 and c.disabled is None


def test_transient_errors_give_up_after_retries_without_disabling():
    c, session, sleeps = caller(responder=lambda n, body: FakeResponse(503, text="busy"))
    with pytest.raises(RuntimeError, match="API error 503") as err:
        c.ask("s", "p", SCHEMA)
    assert err.value.status_code == 503
    assert len(session.calls) == 3 and sleeps == [2.0, 4.0] and c.disabled is None


def test_connection_errors_are_retried():
    c, session, sleeps = caller(responder=lambda n, body: requests.ConnectionError("down") if n < 3 else completion())
    assert c.ask("s", "p", SCHEMA) is not None and len(sleeps) == 2


def test_long_retry_after_means_quota_used_up_and_stops_without_sleeping():
    c, session, sleeps = caller(responder=lambda n, body: FakeResponse(429, headers={"Retry-After": "3600"}))
    with pytest.raises(RuntimeError, match="quota"):
        c.ask("s", "p", SCHEMA)
    assert sleeps == [] and len(session.calls) == 1 and "quota" in c.disabled


# --- agents on other providers -------------------------------------------------------

def gemini_session(weights_json):
    return FakeSession(lambda n, body: completion(content=weights_json, model="gemini-3.8-flash"))


def test_llm_agent_runs_on_gemini_with_the_same_prompts_as_claude():
    data = generate_gbm(["X", "Y"], 60, "1h", seed=4)
    session = gemini_session(reply({"ASSET_A": 0.5}))
    gemini = LLMAgent(provider="gemini", client=session, cache_dir=None, warmup_days=1)
    claude_client = FakeClient(lambda req, n: reply({"ASSET_A": 0.5}))
    claude = LLMAgent(client=claude_client, cache_dir=None, warmup_days=1)
    results = run_backtest(data, [gemini, claude], bars_per_year=BPY).agents
    g = next(r for r in results if r.name.startswith("Gemini"))
    assert g.name == "Gemini(gemini-3.8-flash,every=24,warmup_days=1)"
    assert g.fills and g.errors == [] and g.extra["served_by"] == {"gemini-3.8-flash": 2}
    # same instructions and prompt text, whichever model answers
    sent = session.calls[0]["json"]["messages"]
    assert sent[0]["content"] == claude_client.calls[0]["system"]
    assert sent[1]["content"] == claude_client.calls[0]["messages"][0]["content"]
    claude_extra = next(r for r in results if r.name.startswith("Claude")).extra
    assert set(g.extra) == set(claude_extra) | {"provider"} and g.extra["provider"] == "gemini"


def test_swarm_allocator_runs_on_groq():
    session = FakeSession(lambda n, body: completion(content=shares({"DualMomentum": 0.6, "MACDTrend": 0.4})))
    allocator = ClaudeAllocator(provider="groq", client=session, cache_dir=None)
    swarm = build_swarm(allocator, ["dual_momentum", "macd_trend"])
    result = run_backtest(generate_gbm(["X", "Y"], 30 * 24, "1h"), [swarm], bars_per_year=BPY).agents[0]
    assert result.name == "Swarm(groq)" and len(session.calls) == 5
    assert swarm.allocation == {"DualMomentum": 0.6, "MACDTrend": 0.4}


# --- CLI ------------------------------------------------------------------------

def test_cli_missing_key_is_reported_cleanly(monkeypatch, capsys):
    monkeypatch.delenv("GEMINI_API_KEY")
    code = cli.main(["demo", "--bars", "300", "--agents", "llm", "--llm-provider", "gemini", "--llm-cache", "none"])
    assert code == 0
    out = capsys.readouterr().out
    assert "at most 200 gemini (gemini-3.8-flash) API calls" in out
    assert "stopped: no API key for gemini: set GEMINI_API_KEY" in out


def test_cli_openrouter_without_model_is_an_error(capsys):
    code = cli.main(["demo", "--bars", "300", "--agents", "llm", "--llm-provider", "openrouter", "--llm-cache", "none"])
    assert code == 2 and "explicit model" in capsys.readouterr().err


def test_cli_swarm_llm_allocator_named_after_provider(monkeypatch, tmp_path):
    session = FakeSession(lambda n, body: completion(content=shares({"DualMomentum": 1.0})))
    monkeypatch.setattr("sandbox.llm.openai_compat.requests.Session", lambda: session)
    out = tmp_path / "r.json"
    code = cli.main(["demo", "--bars", "720", "--agents", "swarm:allocator=llm", "--swarm-specialists", "dual_momentum",
                     "--llm-provider", "mistral", "--llm-cache", "none", "--out", str(out)])
    assert code == 0
    saved = out.read_text()
    result = json.loads(saved)
    assert result["agents"][0]["name"] == "Swarm(mistral)"
    assert result["run"]["llm_provider"] == "mistral" and result["run"]["llm_model"] == "mistral-medium-latest"
    assert result["agents"][0]["extra"]["allocator"]["api_calls"] == len(session.calls) == 5
    assert session.calls[0]["headers"]["Authorization"] == f"Bearer {SECRET}"
    assert SECRET not in saved  # keys never reach the results file
