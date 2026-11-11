"""ClaudeCaller tests, plus a golden test that LLMAgent's requests (and so its cache keys) never change.

A fake client stands in for Claude; nothing here touches the network.
"""
import hashlib
import json
import sys

import pytest

from sandbox.agents.llm import LLMAgent
from sandbox.llm import FALLBACK_BETA, ClaudeCaller, ResponseCache, parse_allocations
from sandbox.data import bars_per_year, generate_gbm
from sandbox.replay import run_backtest
from tests.test_agents_llm import ApiError, FakeClient, reply, response

BPY = bars_per_year("1h")

# --- golden requests ------------------------------------------------------------

GOLDEN_SCENARIOS = {
    "default": {},
    "named_no_fallbacks": {"anonymize": False, "use_fallbacks": False, "effort": "high",
                           "model": "claude-haiku-5-5", "max_tokens": 4_000, "fee_bps": 20.0},
    "risk_limits": {"max_weight": 0.4, "target_vol": 0.5, "risk_parity": True,
                    "max_drawdown": 0.25, "cooldown_days": 3},
}

# Computed from the code before the Claude plumbing moved to sandbox/llm/. If these change,
# every cached reply stops matching: do not update them without meaning to.
GOLDEN = {
    "default": ("d2d5f94a48b5522488fd06504d0bbab07db6f386c0b41d9792f57895963c05c3", [
        "86f4922f8bb3f27877657606de9344ff887e6c73e98c23c4fe261c86a949c05b",
        "b06f3b25d64053a149befba5644863af4062fd90607c26116fd724320bfdffec",
        "ff6a56cdb5019c88a658bf1fb6d0bd6d477fefd19173551a8a9279ba73531360",
        "5878c511afdd70915892d8c4742e264b1d0b4fa48d9b9a81dde53616b91a8966",
        "fd8be591f26f1a604c1aa0faf740f5cf3ec3116378cf0489d99fb497cd47ea62",
    ]),
    "named_no_fallbacks": ("a62c94bd95f3b1ea842e573897aacf44eb05450b8dd276d37665e863ddb1bc19", [
        "1da2f5aa2f8ac7ff85289ce9d8a8fbe6d4a976b454eccf71cd483b8894d7aa09",
        "3caf731add022324269833a3896bb2b715daed0fdba5160374ad05323a50fe61",
        "d41c1ea7191d23ec255360a7998e3115a2ceac517f59632f505bab89664fa314",
        "7819ae004a8d2853acf711f90a6c36c9845dab50053d0a81db3e9e706588be79",
        "c87b7b3f6f6f87078aa8677b265da5c7ce6565bc1ee7c9310593481134cae1af",
    ]),
    "risk_limits": ("dfc9b51dbb4c96618ca36c15598e28f7c4046be1020eb4ff45482b899a7b1a64", [
        "2eedf8ac9c2516c74887d64c358c9ce7590f24077f900533eb58eed7cfe91e5e",
        "a5e7c56bd3ba623129868c1be571689df07079c6fdcf6ebb049ffa42020718d0",
        "251ba635480ba92d51bb596930e28d77b27dff5a541e44e563da71648d12a927",
        "ce8bdbe4b38e3d9de14495672441c9ce82eafc8b7cbded08d5ac53adfd3543ea",
        "9711c2ef3968c5ece8400be0bd94ddcfc92e42a703a59f833a865b0c0fda8d1d",
    ]),
}


def golden_run(tmp_path, **kw):
    data = generate_gbm(["BTCUSDT", "ETHUSDT", "SOLUSDT"], 130, "1h", seed=11,
                        start_price={"BTCUSDT": 43_210.0, "ETHUSDT": 2_345.0, "SOLUSDT": 101.5})
    names = ["ASSET_A", "ASSET_B", "ASSET_C"] if kw.get("anonymize", True) else list(data)
    client = FakeClient(lambda req, n: reply({names[0]: 0.15 * n, names[1]: 0.3, names[2]: 0.05},
                                             rationale=f"view {n}"))
    agent = LLMAgent(client=client, warmup_days=1, cache_dir=tmp_path, **kw)
    run_backtest(data, [agent], bars_per_year=BPY)
    return client.calls


@pytest.mark.parametrize("scenario", GOLDEN_SCENARIOS)
def test_llm_agent_requests_are_unchanged(scenario, tmp_path):
    calls = golden_run(tmp_path, **GOLDEN_SCENARIOS[scenario])
    keys = [ResponseCache.key(req) for req in calls]
    # Order-sensitive digest of the exact dicts sent, so even key order is pinned.
    exact = hashlib.sha256(json.dumps(calls, ensure_ascii=False).encode()).hexdigest()
    assert (exact, keys) == GOLDEN[scenario]
    assert sorted(p.stem for p in tmp_path.glob("*.json")) == sorted(keys)  # the agent cached under these keys


def test_llm_agent_summary_is_unchanged(tmp_path):
    """A run mixing good replies, a refusal, a messy reply, an API error, a fallback model and the cap."""
    def answer(req, n):
        return {
            1: reply({"ASSET_A": 0.5}),
            2: response("", stop_reason="refusal"),
            3: reply({"ASSET_A": 0.9, "ASSET_Z": 0.1, "ASSET_B": 0.6}),
            4: ApiError(529),
        }.get(n) or response(reply({"ASSET_B": 0.3}), model="claude-opus-5", tokens=(1234, 321))

    data = generate_gbm(["BTCUSDT", "ETHUSDT"], 200, "1h", seed=5)
    extras, errors = [], []
    for _ in range(2):  # the second run is served partly from the first run's cache
        agent = LLMAgent(client=FakeClient(answer), warmup_days=1, max_calls=6, cache_dir=tmp_path)
        result = run_backtest(data, [agent], bars_per_year=BPY).agents[0]
        own = {k: v for k, v in result.extra.items() if k != "decision_log"}  # the engine adds the log
        extras.append(hashlib.sha256(json.dumps(own).encode()).hexdigest())
        errors.append([e.splitlines()[-1] for e in result.errors])
    assert extras == ["70d49118d9226d03ffccdab22f3c0dceafda369e7a24c00e255de513920ce835",
                      "407e98b1b04bae648ced91156194ed7e896486eb1534fbdab72cb3b006539062"]
    assert errors == [["tests.test_agents_llm.ApiError: HTTP 529"], []]


@pytest.mark.parametrize("error, disabled, last_line, api_calls", [
    (ApiError(401), "Claude API error 401: HTTP 401", "tests.test_agents_llm.ApiError: HTTP 401", 1),
    (TypeError("Could not resolve authentication method."),
     "Claude client setup error: Could not resolve authentication method.",
     "RuntimeError: Claude client setup error: Could not resolve authentication method. "
     "Set ANTHROPIC_API_KEY (or run `ant auth login`).", 0),
])
def test_llm_agent_disable_messages_are_unchanged(error, disabled, last_line, api_calls):
    data = generate_gbm(["BTCUSDT", "ETHUSDT"], 60, "1h", seed=5)
    agent = LLMAgent(client=FakeClient(lambda req, n: error), warmup_days=1, cache_dir=None)
    result = run_backtest(data, [agent], bars_per_year=BPY).agents[0]
    assert result.extra["disabled"] == disabled and result.extra["api_calls"] == api_calls
    assert [e.splitlines()[-1] for e in result.errors] == [last_line]


# --- ClaudeCaller on its own ------------------------------------------------------

SCHEMA = {"type": "object", "properties": {"x": {"type": "number"}}, "required": ["x"]}


def caller(client=None, **kw):
    settings = dict(model="claude-opus-5-5", effort="low", max_tokens=1_000, use_fallbacks=True, cache_dir=None)
    return ClaudeCaller(client=client, **{**settings, **kw})


def test_request_shape_with_and_without_fallbacks():
    base = {
        "model": "claude-opus-5-5",
        "max_tokens": 1_000,
        "system": "sys",
        "messages": [{"role": "user", "content": "hi"}],
        "output_config": {"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
    }
    assert caller().request("sys", "hi", SCHEMA) == {**base, "betas": [FALLBACK_BETA], "fallbacks": "default"}
    assert caller(use_fallbacks=False).request("sys", "hi", SCHEMA) == base
    assert list(caller().request("sys", "hi", SCHEMA)) == [*base, "betas", "fallbacks"]


def test_unknown_effort_is_rejected():
    with pytest.raises(ValueError, match="unknown effort"):
        caller(effort="huge")


def test_cache_miss_calls_the_api_then_hits(tmp_path):
    client = FakeClient(lambda req, n: '{"x": 1}')
    c = caller(client, cache_dir=tmp_path)
    first = c.ask("sys", "hi", SCHEMA)
    assert client.calls == [c.request("sys", "hi", SCHEMA)]
    assert first == {"stop_reason": "end_turn", "text": '{"x": 1}', "model": "claude-opus-5-5", "source": "api"}
    assert (tmp_path / f"{ResponseCache.key(client.calls[0])}.json").exists()
    assert c.ask("sys", "hi", SCHEMA) == {**first, "source": "cache"}
    assert len(client.calls) == 1 and (c.api_calls, c.cache_hits) == (1, 1)
    c.ask("sys", "a different prompt", SCHEMA)
    assert len(client.calls) == 2


def test_without_a_cache_every_ask_calls_the_api():
    client = FakeClient(lambda req, n: '{"x": 1}')
    c = caller(client)
    c.ask("sys", "hi", SCHEMA)
    c.ask("sys", "hi", SCHEMA)
    assert len(client.calls) == c.api_calls == 2 and c.cache_hits == 0


def test_client_is_created_lazily_and_not_needed_for_cache_hits(monkeypatch, tmp_path):
    caller(FakeClient(lambda req, n: '{"x": 1}'), cache_dir=tmp_path).ask("sys", "hi", SCHEMA)
    monkeypatch.setattr(ClaudeCaller, "_get_client", lambda self: pytest.fail("no client needed"))
    c = caller(cache_dir=tmp_path)
    assert c.ask("sys", "hi", SCHEMA)["source"] == "cache"


def test_get_client_is_the_injection_point(monkeypatch):
    client = FakeClient(lambda req, n: '{"x": 1}')
    monkeypatch.setattr(ClaudeCaller, "_get_client", lambda self: client)
    assert caller().ask("sys", "hi", SCHEMA)["text"] == '{"x": 1}' and len(client.calls) == 1


@pytest.mark.parametrize("stop", ["refusal", "max_tokens"])
def test_unusable_stop_reasons_are_cached_and_recorded(stop, tmp_path):
    client = FakeClient(lambda req, n: response("", stop_reason=stop))
    c = caller(client, cache_dir=tmp_path)
    assert c.ask("sys", "hi", SCHEMA) is None
    assert c.ask("sys", "hi", SCHEMA) is None
    assert len(client.calls) == 1 and c.cache_hits == 1
    assert c.issues == [f"no decision: stop_reason={stop}; holding"] * 2
    assert c.disabled is None


def test_other_stop_reasons_are_not_cached(tmp_path):
    client = FakeClient(lambda req, n: response("", stop_reason="pause_turn"))
    c = caller(client, cache_dir=tmp_path)
    assert c.ask("sys", "hi", SCHEMA) is None and c.ask("sys", "hi", SCHEMA) is None
    assert len(client.calls) == 2 and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_persistent_api_errors_disable_and_raise(status, tmp_path):
    c = caller(FakeClient(lambda req, n: ApiError(status)), cache_dir=tmp_path)
    with pytest.raises(ApiError):
        c.ask("sys", "hi", SCHEMA)
    assert c.disabled == f"Claude API error {status}: HTTP {status}"
    assert c.api_calls == 1 and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("error", [ApiError(529), ApiError(500), ConnectionError("reset")])
def test_transient_errors_raise_without_disabling(error):
    c = caller(FakeClient(lambda req, n: error))
    with pytest.raises(type(error)):
        c.ask("sys", "hi", SCHEMA)
    assert c.disabled is None and c.api_calls == 1


def test_setup_type_error_disables_and_is_not_an_api_call():
    c = caller(FakeClient(lambda req, n: TypeError("Could not resolve authentication method.")))
    with pytest.raises(RuntimeError, match="Set ANTHROPIC_API_KEY"):
        c.ask("sys", "hi", SCHEMA)
    assert c.disabled == "Claude client setup error: Could not resolve authentication method."
    assert c.api_calls == 0


def test_missing_anthropic_package_disables(monkeypatch):
    monkeypatch.setitem(sys.modules, "anthropic", None)  # makes `import anthropic` raise ImportError
    c = caller()
    with pytest.raises(RuntimeError, match=r"pip install -e"):
        c.ask("sys", "hi", SCHEMA)
    assert c.disabled == "the anthropic package is not installed" and c.api_calls == 0


def test_client_creation_failure_disables(monkeypatch):
    anthropic = pytest.importorskip("anthropic")

    def no_credentials():
        raise ValueError("no credentials")

    monkeypatch.setattr(anthropic, "Anthropic", no_credentials)
    c = caller()
    with pytest.raises(RuntimeError, match="Set ANTHROPIC_API_KEY"):
        c.ask("sys", "hi", SCHEMA)
    assert c.disabled == "could not create Claude client: no credentials" and c.api_calls == 0


def test_usage_counts_tokens_cost_and_serving_model():
    replies = {1: response("{}", tokens=(1000, 200)), 2: response("{}", model="claude-opus-5", tokens=(500, 100)),
               3: response("{}", model=None, tokens=(0, 0))}
    c = caller(FakeClient(lambda req, n: replies[n]))
    for prompt in ("a", "b", "c"):
        c.ask("sys", prompt, SCHEMA)
    assert c.usage() == {
        "api_calls": 3, "cache_hits": 0, "input_tokens": 1500, "output_tokens": 300,
        "est_cost_usd": round(1500 / 1e6 * 4 + 300 / 1e6 * 20, 4),
        "served_by": {"claude-opus-5-5": 1, "claude-opus-5": 1, "unknown": 1},
    }
    assert caller(model="claude-unknown").usage()["est_cost_usd"] is None


def test_reset_clears_counters_issues_and_disabled():
    c = caller(FakeClient(lambda req, n: response("", stop_reason="refusal") if n == 1 else ApiError(401)))
    c.ask("sys", "a", SCHEMA)
    with pytest.raises(ApiError):
        c.ask("sys", "b", SCHEMA)
    assert c.issues and c.disabled and c.api_calls == 2
    c.reset()
    assert (c.issues, c.disabled) == ([], None)
    assert c.usage() == {"api_calls": 0, "cache_hits": 0, "input_tokens": 0, "output_tokens": 0,
                         "est_cost_usd": 0.0, "served_by": {}}


@pytest.mark.parametrize("bad", ["{not json", json.dumps([1]), json.dumps({"text": "x"}),
                                 json.dumps({"stop_reason": "end_turn", "text": 1})])
def test_corrupt_cache_entries_are_misses(bad, tmp_path):
    client = FakeClient(lambda req, n: '{"x": 2}')
    c = caller(client, cache_dir=tmp_path)
    (tmp_path / f"{ResponseCache.key(c.request('sys', 'hi', SCHEMA))}.json").write_text(bad)
    assert c.ask("sys", "hi", SCHEMA)["source"] == "api" and c.cache_hits == 0
    assert c.ask("sys", "hi", SCHEMA)["source"] == "cache"  # the bad entry was replaced


def test_cache_write_failure_keeps_the_reply(monkeypatch, tmp_path):
    def broken_put(self, key, record):
        raise OSError("disk full")

    monkeypatch.setattr(ResponseCache, "put", broken_put)
    c = caller(FakeClient(lambda req, n: '{"x": 1}'), cache_dir=tmp_path)
    assert c.ask("sys", "hi", SCHEMA)["text"] == '{"x": 1}'
    assert c.issues == ["could not write reply to cache: disk full"]


def test_parse_allocations_names_the_key_in_issues():
    text = json.dumps({"rationale": "r", "allocations": [{"specialist": "trend", "weight": 0.5},
                                                         {"specialist": "ghost", "weight": 0.2}]})
    weights, rationale, issues = parse_allocations(text, ["trend", "reversion"], key="specialist")
    assert weights == {"trend": 0.5, "reversion": 0.0} and rationale == "r"
    assert issues == ["ignored unknown specialist 'ghost'", "no weight for reversion; treated as 0"]
