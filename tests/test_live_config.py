"""Live session configs: names, go-live rounding, validation and round trips."""
import json

import pytest

from sandbox.cli import build_agent
from sandbox.data import parse_date
from sandbox.live import LiveConfig, bar_open, list_names, load_config, new_config, save_config, validate_name
from sandbox.live.config import default_llm

H = 3_600_000
NOW = parse_date("2026-11-04T13:37:12") + 345


def config(**kw):
    base = dict(symbols=["btcusdt", "ETHUSDT"], interval="1h", agents=["buy_and_hold", "sma_trend"], now_ms=NOW)
    return new_config(kw.pop("name", "btc-eth_1"), **{**base, **kw})


def test_new_config_starts_with_the_forming_bar():
    c = config()
    assert c.started_at == parse_date("2026-11-04T13:00") and c.created_at == "2026-11-04T13:37:12Z"
    assert c.symbols == ("BTCUSDT", "ETHUSDT") and c.cash == 10_000.0 and c.warmup_days == 90.0
    assert c.warmup_start == c.started_at - 90 * 24 * H
    assert config(interval="4h").started_at == parse_date("2026-11-04T12:00")
    assert config(interval="1d").started_at == parse_date("2026-11-04")
    assert config(interval="15m").started_at == parse_date("2026-11-04T13:30")
    assert bar_open(parse_date("2026-11-04T13:00"), "1h") == parse_date("2026-11-04T13:00")  # a bar's own open
    assert config(warmup_days=0.5).warmup_start == c.started_at - 12 * H
    assert config(warmup_days=0.01).warmup_start == c.started_at - H  # rounded out to a whole bar


def test_default_llm_settings_resolve_the_model():
    assert config().llm == {"provider": "anthropic", "model": "claude-opus-5-5", "effort": "medium",
                            "base_url": None, "json_mode": "schema", "cache": "data/llm_cache"}
    assert default_llm("gemini")["model"] == "gemini-3.8-flash"
    assert default_llm("gemini", "gemini-x")["model"] == "gemini-x"
    assert default_llm("openrouter")["model"] is None  # has no default; llm agents will ask for one


def test_round_trip_through_a_file(tmp_path):
    c = config(swarm_specialists=["dual_momentum", "macd_trend"], fee_bps=7, slippage_bps=2.5, cash=500,
               llm={**default_llm("groq"), "effort": "high", "cache": "none", "json_mode": "object"})
    assert LiveConfig.from_dict(c.to_dict()) == c
    path = save_config(c, tmp_path)
    assert path == tmp_path / "btc-eth_1.json"
    saved = json.loads(path.read_text())
    assert list(saved) == ["name", "created_at", "started_at", "symbols", "interval", "agents", "swarm_specialists",
                           "cash", "fee_bps", "slippage_bps", "warmup_days", "llm"]
    assert saved["swarm_specialists"] == ["dual_momentum", "macd_trend"] and saved["cash"] == 500.0
    assert load_config(tmp_path, "btc-eth_1") == c


def test_save_refuses_to_overwrite_unless_replacing(tmp_path):
    save_config(config(), tmp_path)
    with pytest.raises(ValueError, match="already exists.*--replace"):
        save_config(config(cash=1), tmp_path)
    save_config(config(cash=1), tmp_path, replace=True)
    assert load_config(tmp_path, "btc-eth_1").cash == 1.0


@pytest.mark.parametrize("name", ["", "Upper", "-dash", "_under", "a" * 42, "has space", "a/b", "a.b", "é", 7])
def test_bad_names(name):
    with pytest.raises(ValueError, match="bad session name"):
        validate_name(name)


@pytest.mark.parametrize("name", ["a", "0", "a" * 41, "btc-eth_1h"])
def test_good_names(name):
    assert validate_name(name) == name


@pytest.mark.parametrize("change, message", [
    ({"symbols": []}, "bad symbols"),
    ({"symbols": ["BTC/USDT"]}, "bad symbols"),
    ({"symbols": ["BTCUSDT", "BTCUSDT"]}, "unique"),
    ({"symbols": "BTCUSDT"}, "symbols must be a list"),
    ({"agents": []}, "agents must be"),
    ({"agents": ["  "]}, "agents must be"),
    ({"swarm_specialists": []}, "swarm_specialists must be"),
    ({"interval": "2h"}, "Unknown interval"),
    ({"started_at": 1}, "started_at must be"),
    ({"started_at": 1.5}, "started_at must be"),
    ({"cash": 0}, "cash must be > 0"),
    ({"cash": True}, "cash must be a number"),
    ({"fee_bps": "10"}, "fee_bps must be a number"),
    ({"slippage_bps": 10_000}, "between 0 and 10000"),
    ({"warmup_days": -1}, "warmup_days"),
    ({"warmup_days": 4000}, "warmup_days"),
    ({"warmup_days": float("nan")}, "warmup_days"),
    ({"name": "Bad"}, "bad session name"),
    ({"created_at": ""}, "created_at"),
    ({"llm": {"provider": "anthropic"}}, "llm must be an object"),
    ({"llm": {**default_llm(), "provider": "skynet"}}, "unknown llm provider"),
    ({"llm": {**default_llm(), "effort": "huge"}}, "unknown llm effort"),
    ({"llm": {**default_llm(), "json_mode": "xml"}}, "json_mode"),
    ({"llm": {**default_llm(), "cache": ""}}, "llm cache"),
    ({"llm": {**default_llm(), "model": 5}}, "llm model"),
])
def test_invalid_configs_are_rejected(change, message):
    raw = {**config().to_dict(), **change}
    with pytest.raises(ValueError, match=message):
        LiveConfig.from_dict(raw)


def test_missing_and_unknown_keys_are_rejected():
    raw = config().to_dict()
    del raw["cash"]
    with pytest.raises(ValueError, match="missing \\['cash'\\]"):
        LiveConfig.from_dict(raw)
    with pytest.raises(ValueError, match="unknown \\['extra'\\]"):
        LiveConfig.from_dict({**config().to_dict(), "extra": 1})
    with pytest.raises(ValueError, match="JSON object"):
        LiveConfig.from_dict([])


def test_load_errors(tmp_path):
    with pytest.raises(ValueError, match="no live session 'nope'"):
        load_config(tmp_path, "nope")
    (tmp_path / "broken.json").write_text("{not json")
    with pytest.raises(ValueError, match="not valid JSON"):
        load_config(tmp_path, "broken")
    (tmp_path / "other.json").write_text(json.dumps(config().to_dict()))
    with pytest.raises(ValueError, match="file name must match"):
        load_config(tmp_path, "other")


def test_list_names_only_lists_session_configs(tmp_path):
    assert list_names(tmp_path / "missing") == []
    save_config(config(name="b"), tmp_path)
    save_config(config(name="a"), tmp_path)
    (tmp_path / "Not-A-Name.json").write_text("{}")
    (tmp_path / ".a.json.x1.tmp").write_text("{}")
    (tmp_path / "notes.txt").write_text("")
    assert list_names(tmp_path) == ["a", "b"]


def test_args_build_agents_exactly_like_the_cli():
    c = config(agents=["sma_crossover:fast=5,slow=20", "llm:decide_every=12", "swarm:allocator=momentum"],
               swarm_specialists=["dual_momentum", "macd_trend"], fee_bps=20,
               llm={**default_llm(), "cache": "none"})
    args = c.args()
    assert (args.command, args.interval, args.agents, args.fee_bps, args.llm_cache) == (
        "live", "1h", list(c.agents), 20.0, "none")
    names = [build_agent(spec, args).name for spec in c.agents]
    assert names == ["SMACrossover(fast=5,slow=20)", "Claude(opus-5-5,every=12)", "Swarm(momentum)"]
    assert build_agent("sma_trend", args).cost_rate == pytest.approx(0.0025)
