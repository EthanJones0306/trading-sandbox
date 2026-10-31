"""LLMAgent tests. A fake client stands in for Claude; nothing here touches the network."""
import json
import re
from types import SimpleNamespace

import pytest

from sandbox.agents.llm import (
    FALLBACK_BETA,
    LLMAgent,
    ResponseCache,
    asset_features,
    daily_closes,
    parse_decision,
    rebalance_orders,
)
from sandbox.data import bars_per_year, generate_gbm
from sandbox.replay import run_backtest
from sandbox.types import Candle, FillKind, PortfolioView, Side, SpotHolding

BPY = bars_per_year("1h")
SYMBOLS = ["BTCUSDT", "ETHUSDT"]


def candles(n=200, seed=3):
    return generate_gbm(SYMBOLS, n, "1h", seed=seed, start_price={"BTCUSDT": 43_210.0, "ETHUSDT": 2_345.0})


def reply(weights, rationale="steady"):
    return json.dumps({"rationale": rationale,
                       "allocations": [{"asset": a, "weight": w} for a, w in weights.items()]})


class FakeClient:
    """Records each request and answers with `responder(request, call_number)`."""

    def __init__(self, responder):
        self.responder = responder
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **request):
        self.calls.append(request)
        result = self.responder(request, len(self.calls))
        if isinstance(result, Exception):
            raise result
        if isinstance(result, SimpleNamespace):
            return result
        return response(result)


def response(text, stop_reason="end_turn", model="claude-opus-5-5", tokens=(1000, 200)):
    return SimpleNamespace(
        stop_reason=stop_reason,
        model=model,
        content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)],
        usage=SimpleNamespace(input_tokens=tokens[0], output_tokens=tokens[1]),
    )


def fixed(weights):
    return lambda request, n: reply(weights)


def agent(client, **kw):
    kw.setdefault("warmup_days", 1)
    kw.setdefault("cache_dir", None)
    return LLMAgent(client=client, **kw)


def user_prompt(request):
    return request["messages"][0]["content"]


class ApiError(Exception):
    def __init__(self, status_code):
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


# --- scheduling and request shape -------------------------------------------

def test_decides_after_warmup_then_every_n_bars():
    client = FakeClient(fixed({"ASSET_A": 0.5, "ASSET_B": 0.3}))
    run_backtest(candles(200), [agent(client, decide_every=24)], bars_per_year=BPY)
    # decide() runs on bars 0..198; first decision at bar 24 (1 day elapsed), then every 24 bars
    assert len(client.calls) == 8


def test_request_uses_structured_output_effort_and_fallbacks():
    client = FakeClient(fixed({"ASSET_A": 0.5}))
    run_backtest(candles(30), [agent(client, effort="high")], bars_per_year=BPY)
    req = client.calls[0]
    assert req["model"] == "claude-opus-5-5"
    assert req["betas"] == [FALLBACK_BETA] and req["fallbacks"] == "default"
    assert req["output_config"]["effort"] == "high"
    schema = req["output_config"]["format"]["schema"]
    assert req["output_config"]["format"]["type"] == "json_schema"
    assert schema["properties"]["allocations"]["items"]["properties"]["asset"]["enum"] == ["ASSET_A", "ASSET_B"]
    assert schema["additionalProperties"] is False
    assert not ({"temperature", "top_p", "top_k", "thinking"} & set(req))
    assert req["max_tokens"] == 16_000


def test_fallbacks_can_be_turned_off():
    client = FakeClient(fixed({"ASSET_A": 0.5}))
    run_backtest(candles(30), [agent(client, use_fallbacks=False)], bars_per_year=BPY)
    assert "betas" not in client.calls[0] and "fallbacks" not in client.calls[0]


def test_anonymized_prompt_hides_names_prices_and_dates():
    client = FakeClient(fixed({"ASSET_A": 0.5}))
    run_backtest(candles(100), [agent(client)], bars_per_year=BPY)
    for req in client.calls:
        text = user_prompt(req) + req["system"]
        for leak in ("BTC", "ETH", "USDT"):
            assert leak not in text, leak
        # no real price levels (thousands) or years: every number has at most 3 integer digits
        assert re.findall(r"(?<![\d.])\d{4,}", text) == []
        assert "ASSET_A" in text and "indexed" in text


def test_named_prompt_includes_symbols_and_date():
    client = FakeClient(fixed({"BTCUSDT": 0.5}))
    run_backtest(candles(30), [agent(client, anonymize=False)], bars_per_year=BPY)
    text = user_prompt(client.calls[0])
    assert "BTCUSDT" in text and "2024-01-02" in text


def test_prompt_uses_no_future_data():
    """Prompts sent before bar k are identical whether or not later bars exist."""
    full, short = candles(150), {s: v[:100] for s, v in candles(150).items()}
    c_full, c_short = FakeClient(fixed({"ASSET_A": 0.4})), FakeClient(fixed({"ASSET_A": 0.4}))
    run_backtest(full, [agent(c_full)], bars_per_year=BPY)
    run_backtest(short, [agent(c_short)], bars_per_year=BPY)
    assert len(c_short.calls) >= 3
    assert c_full.calls[:len(c_short.calls)] == c_short.calls


def test_prompt_reports_recent_decisions_and_cost():
    client = FakeClient(lambda req, n: reply({"ASSET_A": 0.2 * n}, rationale=f"view {n}"))
    run_backtest(candles(130), [agent(client, fee_bps=20, slippage_bps=10)], bars_per_year=BPY)
    third = user_prompt(client.calls[2])
    assert "view 1" in third and "view 2" in third and "0.30%" in third
    assert "Decision 3." in third


# --- trading behaviour ------------------------------------------------------

def test_weights_become_positions_without_rejections():
    data = candles(60)
    client = FakeClient(fixed({"ASSET_A": 0.5, "ASSET_B": 0.3}))
    result = run_backtest(data, [agent(client)], bars_per_year=BPY)
    r = result.agents[0]
    assert r.rejections == [] and r.errors == []
    buys = [f for f in r.fills if f.kind == FillKind.SPOT_BUY]
    assert {f.symbol for f in buys} == set(SYMBOLS)
    first_fill_time = buys[0].time
    i = [c.open_time for c in data["BTCUSDT"]].index(first_fill_time)
    equity = r.equity_curve[i][1]
    btc_value = sum(f.quantity for f in buys if f.symbol == "BTCUSDT" and f.time == first_fill_time) * data["BTCUSDT"][i].close
    assert btc_value / equity == pytest.approx(0.5 * 0.99, abs=0.01)


def test_moving_to_cash_sells_everything():
    client = FakeClient(lambda req, n: reply({"ASSET_A": 0.6, "ASSET_B": 0.3} if n == 1 else {}))
    result = run_backtest(candles(80), [agent(client)], bars_per_year=BPY)
    kinds = [f.kind for f in result.agents[0].fills]
    assert kinds.count(FillKind.SPOT_BUY) == 2 and kinds.count(FillKind.SPOT_SELL) == 2
    assert result.agents[0].equity_curve[-1][1] == pytest.approx(
        result.agents[0].equity_curve[-2][1])  # all cash: equity flat at the end


# --- cache, budget and failures ---------------------------------------------

def test_cache_makes_reruns_free_and_identical(tmp_path):
    data = candles(120)
    c1 = FakeClient(fixed({"ASSET_A": 0.5, "ASSET_B": 0.4}))
    a1 = agent(c1, cache_dir=tmp_path)
    r1 = run_backtest(data, [a1], bars_per_year=BPY)
    c2 = FakeClient(lambda req, n: pytest.fail("should not call the API"))
    a2 = agent(c2, cache_dir=tmp_path)
    r2 = run_backtest(data, [a2], bars_per_year=BPY)
    assert r1.agents[0].fills == r2.agents[0].fills
    assert r2.agents[0].extra["api_calls"] == 0
    assert r2.agents[0].extra["cache_hits"] == r1.agents[0].extra["api_calls"] == len(c1.calls)


def test_corrupt_cache_entry_is_a_miss(tmp_path):
    cache = ResponseCache(tmp_path)
    key = cache.key({"a": 1})
    (tmp_path / f"{key}.json").write_text("{not json")
    assert cache.get(key) is None
    cache.put(key, {"stop_reason": "end_turn", "text": "x"})
    assert cache.get(key)["text"] == "x"
    assert ResponseCache(None).get(key) is None


def test_max_calls_caps_spending():
    client = FakeClient(fixed({"ASSET_A": 0.5}))
    result = run_backtest(candles(200), [agent(client, max_calls=2)], bars_per_year=BPY)
    assert len(client.calls) == 2
    assert any("max_calls=2" in i for i in result.agents[0].extra["issues"])


@pytest.mark.parametrize("stop", ["refusal", "max_tokens"])
def test_unusable_stop_reasons_hold(stop):
    client = FakeClient(lambda req, n: response("", stop_reason=stop))
    result = run_backtest(candles(60), [agent(client)], bars_per_year=BPY)
    assert result.agents[0].fills == []
    assert any(stop in i for i in result.agents[0].extra["issues"])


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_persistent_api_errors_disable_the_agent(status):
    client = FakeClient(lambda req, n: ApiError(status))
    result = run_backtest(candles(200), [agent(client)], bars_per_year=BPY)
    assert len(client.calls) == 1
    assert len(result.agents[0].errors) == 1
    assert str(status) in result.agents[0].extra["disabled"]


def test_missing_credentials_disable_the_agent():
    client = FakeClient(lambda req, n: TypeError("Could not resolve authentication method."))
    result = run_backtest(candles(200), [agent(client)], bars_per_year=BPY)
    assert len(client.calls) == 1
    assert "ANTHROPIC_API_KEY" in result.agents[0].errors[0]


def test_transient_errors_retry_at_the_next_decision_not_every_bar():
    client = FakeClient(lambda req, n: ApiError(529) if n == 1 else reply({"ASSET_A": 0.5}))
    result = run_backtest(candles(200), [agent(client)], bars_per_year=BPY)
    assert len(client.calls) == 8  # same schedule as a run without errors
    assert len(result.agents[0].errors) == 1 and result.agents[0].extra["disabled"] is None
    assert result.agents[0].fills


def test_summary_counts_tokens_cost_and_serving_model():
    client = FakeClient(lambda req, n: response(reply({"ASSET_A": 0.5}), model="claude-opus-5" if n == 2 else "claude-opus-5-5"))
    result = run_backtest(candles(100), [agent(client)], bars_per_year=BPY)
    extra = result.agents[0].extra
    n = len(client.calls)
    assert extra["input_tokens"] == 1000 * n and extra["output_tokens"] == 200 * n
    assert extra["est_cost_usd"] == pytest.approx(n * (1000 * 4 + 200 * 20) / 1e6)
    assert extra["served_by"] == {"claude-opus-5-5": n - 1, "claude-opus-5": 1}
    assert len(extra["decisions"]) == n
    json.dumps(result.to_dict(), allow_nan=False)


def test_agent_instance_can_run_twice():
    client = FakeClient(fixed({"ASSET_A": 0.5}))
    a = agent(client)
    first = run_backtest(candles(100), [a], bars_per_year=BPY).agents[0]
    second = run_backtest(candles(100), [a], bars_per_year=BPY).agents[0]
    assert first.fills == second.fills
    assert second.extra["api_calls"] == first.extra["api_calls"]


def test_constructor_validation():
    for bad in ({"decide_every": 0}, {"decide_every": 2.5}, {"effort": "huge"},
                {"rebalance_threshold": 1.5}, {"max_calls": -1}, {"warmup_days": -1}):
        with pytest.raises(ValueError):
            LLMAgent(client=object(), **bad)


# --- pure helpers -----------------------------------------------------------

def test_parse_decision_cleans_bad_input():
    weights, rationale, issues = parse_decision(json.dumps({
        "rationale": "  mixed  ",
        "allocations": [
            {"asset": "A", "weight": 0.9}, {"asset": "B", "weight": 0.6},
            {"asset": "Z", "weight": 0.1}, {"asset": "A", "weight": 0.8},
            {"asset": "B", "weight": True}, "junk",
        ],
    }), ["A", "B", "C"])
    assert rationale == "mixed"
    assert weights == pytest.approx({"A": 0.8 / 1.4, "B": 0.6 / 1.4, "C": 0.0})
    joined = " | ".join(issues)
    for expected in ("unknown asset 'Z'", "listed twice", "non-numeric", "no weight for C", "scaled down", "junk"):
        assert expected in joined


def test_parse_decision_clips_and_rejects_garbage():
    weights, _, issues = parse_decision(reply({"A": -0.5, "B": 3}), ["A", "B"])
    assert weights == {"A": 0.0, "B": 1.0} and len(issues) == 2
    assert parse_decision("not json", ["A"])[0] is None
    assert parse_decision(json.dumps([1, 2]), ["A"])[0] is None
    assert parse_decision(json.dumps({"rationale": "x"}), ["A"])[0] is None


def view(cash, holdings=(), prices=None):
    hs = {s: SpotHolding(s, q, avg) for s, q, avg in holdings}
    equity = cash + sum(q * prices[s] for s, q, _ in holdings)
    return PortfolioView(cash=cash, holdings=hs, positions=(), equity=equity)


def test_rebalance_buys_from_cash_with_headroom():
    prices = {"A": 100.0, "B": 50.0}
    orders = rebalance_orders(view(10_000, prices=prices), prices, {"A": 0.5, "B": 0.5}, cost_rate=0.0015)
    assert [o.side for o in orders] == [Side.BUY, Side.BUY]
    spend = sum(o.quantity * prices[o.symbol] * 1.0015 for o in orders)
    assert spend <= 10_000 * 0.99 + 1e-6


def test_rebalance_sells_first_skips_small_changes_and_exits_to_zero():
    prices = {"A": 100.0, "B": 100.0, "C": 100.0}
    pv = view(1_000, [("A", 50, 90), ("B", 40, 90), ("C", 0.001, 90)], prices)  # equity 10_000.1
    orders = rebalance_orders(pv, prices, {"A": 0.2, "B": 0.4, "C": 0.0}, threshold=0.02)
    # A: 50% -> ~20% sell; B: 40% -> 39.6% skipped (under 2%); C: dust sold out
    assert [(o.symbol, o.side) for o in orders] == [("A", Side.SELL), ("C", Side.SELL)]
    # targets total 0.6, well under the 99% cap, so the 20% target is used as given
    assert orders[0].quantity == pytest.approx((5_000 - 0.2 * 10_000.1) / 100, rel=1e-9)
    assert orders[1].quantity == 0.001


def test_rebalance_scales_buys_to_cash_after_sells():
    prices = {"A": 100.0, "B": 100.0}
    pv = view(0, [("A", 100, 100)], prices)
    orders = rebalance_orders(pv, prices, {"A": 0.0, "B": 1.0}, cost_rate=0.001)
    sell, buy = orders
    assert sell.side == Side.SELL and sell.quantity == 100
    assert buy.quantity * 100 * 1.001 <= 10_000 * 0.999 * 0.99 + 1e-6


def test_rebalance_with_no_equity_does_nothing():
    assert rebalance_orders(PortfolioView(0.0, {}, (), 0.0), {"A": 1.0}, {"A": 1.0}) == []


def bars(closes, step_ms=3_600_000):
    return [Candle("X", i * step_ms, c, c * 1.01, c * 0.99, c, 1) for i, c in enumerate(closes)]


def test_asset_features_values():
    closes = [100.0 + i for i in range(800)]  # rising 1 per hour
    f = asset_features(bars(closes), bars_per_day=24)
    last = closes[-1]
    assert f["return_1d"] == pytest.approx(round(100 * (last / closes[-25] - 1), 2))
    assert f["return_30d"] == pytest.approx(round(100 * (last / closes[-721] - 1), 2))
    assert f["vs_7d_average"] > 0 and f["volatility_7d"] > 0
    assert f["from_30d_high"] == pytest.approx(round(100 * (1 / 1.01 - 1), 2))


def test_asset_features_none_when_history_is_short():
    f = asset_features(bars([100.0, 101.0, 102.0]), bars_per_day=24)
    assert set(v for k, v in f.items()) == {None}


def test_daily_closes_samples_one_per_day_ending_now():
    closes = [float(i) for i in range(100)]
    assert daily_closes(bars(closes), 24, 14) == [3.0, 27.0, 51.0, 75.0, 99.0]
    assert daily_closes(bars(closes), 24, 2) == [75.0, 99.0]


# --- regressions from the review --------------------------------------------

def test_capped_run_replays_identically_and_free(tmp_path):
    data = candles(200)
    c1 = FakeClient(lambda req, n: reply({"ASSET_A": 0.1 * n}))
    r1 = run_backtest(data, [agent(c1, max_calls=3, cache_dir=tmp_path)], bars_per_year=BPY).agents[0]
    c2 = FakeClient(lambda req, n: pytest.fail("a capped re-run must not call the API"))
    r2 = run_backtest(data, [agent(c2, max_calls=3, cache_dir=tmp_path)], bars_per_year=BPY).agents[0]
    assert len(c1.calls) == 3 and r2.extra["api_calls"] == 0 and r2.extra["cache_hits"] == 3
    assert r1.fills == r2.fills and r1.equity_curve == r2.equity_curve


def test_default_name_lists_non_default_settings():
    assert LLMAgent(client=object()).name == "Claude(opus-5-5,every=24)"
    assert LLMAgent(client=object(), anonymize=False, effort="high").name == "Claude(opus-5-5,every=24,effort=high,anonymize=0)"
    assert LLMAgent(client=object(), name="mine").name == "mine"


def test_decide_works_without_on_start():
    from sandbox.replay import ReplaySnapshot
    data = candles(40)
    client = FakeClient(fixed({"ASSET_A": 0.5}))
    a = agent(client)
    pv = PortfolioView(cash=10_000.0, holdings={}, positions=(), equity=10_000.0)
    placed = [a.decide(ReplaySnapshot(data, tuple(SYMBOLS), i), pv) for i in range(30)]
    assert len(client.calls) == 1  # one decision at bar 24, after the 1-day warmup
    assert [i for i, orders in enumerate(placed) if orders] == [24]
    assert placed[24][0].symbol == "BTCUSDT" and placed[24][0].side == Side.BUY


def test_setup_errors_are_not_counted_as_api_calls():
    client = FakeClient(lambda req, n: TypeError("Could not resolve authentication method."))
    result = run_backtest(candles(60), [agent(client)], bars_per_year=BPY)
    assert result.agents[0].extra["api_calls"] == 0


def test_api_errors_count_as_calls():
    client = FakeClient(lambda req, n: ApiError(529))
    result = run_backtest(candles(60), [agent(client)], bars_per_year=BPY)
    assert result.agents[0].extra["api_calls"] == len(client.calls) == 2


def test_cache_record_missing_fields_is_a_miss(tmp_path):
    cache = ResponseCache(tmp_path)
    for bad in ({"stop_reason": "end_turn", "model": None}, {"text": "x"}, {"stop_reason": 1, "text": "x"}, [1]):
        (tmp_path / "k.json").write_text(json.dumps(bad))
        assert cache.get("k") is None


def test_cache_write_failure_keeps_the_decision(monkeypatch, tmp_path):
    def broken_put(self, key, record):
        raise OSError("disk full")

    monkeypatch.setattr(ResponseCache, "put", broken_put)
    client = FakeClient(fixed({"ASSET_A": 0.5}))
    result = run_backtest(candles(60), [agent(client, cache_dir=tmp_path)], bars_per_year=BPY).agents[0]
    assert result.fills and result.errors == []
    assert any("disk full" in i for i in result.extra["issues"])


def test_cache_put_leaves_no_temp_files(tmp_path):
    cache = ResponseCache(tmp_path)
    cache.put("abc", {"stop_reason": "end_turn", "text": "x"})
    cache.put("abc", {"stop_reason": "end_turn", "text": "y"})
    assert [p.name for p in tmp_path.iterdir()] == ["abc.json"]
    assert cache.get("abc")["text"] == "y"


def test_huge_integer_weight_is_clipped_not_raised():
    text = '{"rationale": "x", "allocations": [{"asset": "A", "weight": 1' + "0" * 400 + '}]}'
    weights, _, issues = parse_decision(text, ["A"])
    assert weights == {"A": 1.0} and any("clipped" in i for i in issues)


@pytest.mark.parametrize("bad", [{"warmup_days": float("nan")}, {"warmup_days": float("inf")},
                                 {"rebalance_threshold": float("nan")}, {"max_calls": 2.5}])
def test_non_finite_settings_rejected(bad):
    with pytest.raises(ValueError):
        LLMAgent(client=object(), **bad)
