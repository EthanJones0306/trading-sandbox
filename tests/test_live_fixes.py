"""Review fixes: offline LLM replay, history backfill, clock skew, bad symbols, config reloads, bad bars."""
import json
import os
import threading
from dataclasses import replace

import pytest

from sandbox import data
from sandbox.cli import main
from sandbox.data import CandleStore
from sandbox.live import commands, run_forever, save_config
from sandbox.llm import ClaudeCaller, OpenAICompatibleCaller
from sandbox.llm.caller import OFFLINE_MISS
from tests.test_agents_llm import ApiError, FakeClient, reply
from tests.test_live_session import (
    AFTER, GO_LIVE, H, SYMBOLS, FakeMarket, make_config, open_session, read, without_clock,
)
from tests.test_llm_providers import SCHEMA, caller as openai_caller


@pytest.fixture
def store(tmp_path):
    with CandleStore(tmp_path / "market.db") as s:
        yield s


def llm_result(payload, prefix):
    return next(a for a in payload["agents"] if a["name"].startswith(prefix))


# --- 1. a restart never calls an LLM API for bars already traded ------------------------------------------

def test_offline_callers_answer_only_from_the_cache(tmp_path):
    client = FakeClient(lambda request, n: reply({"A": 1.0}))
    claude = ClaudeCaller(model="claude-opus-5-5", effort="low", max_tokens=100, use_fallbacks=False,
                          cache_dir=tmp_path, client=client)
    assert claude.ask("s", "p", SCHEMA)["source"] == "api"
    claude.offline = True
    assert claude.ask("s", "p", SCHEMA)["source"] == "cache"
    assert claude.ask("s", "other prompt", SCHEMA) is None
    assert len(client.calls) == 1 and claude.api_calls == 1 and claude.disabled is None
    assert claude.issues == [OFFLINE_MISS]

    gemini, session, _ = openai_caller("gemini", cache_dir=tmp_path / "g")
    gemini.offline = True
    assert gemini.ask("s", "p", SCHEMA) is None
    assert session.calls == [] and gemini.api_calls == 0 and gemini.disabled is None
    assert gemini.issues == [OFFLINE_MISS]


@pytest.mark.parametrize("agents, prefix", [
    (("buy_and_hold", "llm:decide_every=6,warmup_days=0"), "Claude"),
    (("buy_and_hold", "swarm:allocator=llm,allocate_every_days=0.25,rebalance_every=6"), "Swarm"),
])
def test_a_failed_live_call_is_not_retried_by_the_restart_replay(store, tmp_path, monkeypatch, agents, prefix):
    def respond(request, n):
        return ApiError(529) if n == 2 else reply({"ASSET_A": 0.6, "ASSET_B": 0.3}) if prefix == "Claude" else \
            json.dumps({"rationale": "x", "allocations": [{"specialist": "DualMomentum", "weight": 1.0}]})

    client = FakeClient(respond)
    monkeypatch.setattr(ClaudeCaller, "_get_client", lambda self: client)
    config = make_config(agents=agents, cache=str(tmp_path / "cache"))
    market = FakeMarket()
    session = open_session(config, market, store, tmp_path)
    for _ in range(24):
        market.advance(1)
        session.poll()
    calls = len(client.calls)
    assert calls >= 3  # the second call failed live, later ones succeeded
    live = llm_result(read(session), prefix)

    again = open_session(config, market, store, tmp_path)
    assert len(client.calls) == calls  # nothing asked for the past, not even the failed decision
    replayed = llm_result(read(again), prefix)
    assert replayed["fills"] == live["fills"] and replayed["equity_curve"] == live["equity_curve"]
    assert replayed["metrics"] == live["metrics"]


def test_bars_never_traded_are_still_decided_after_downtime(store, tmp_path, monkeypatch):
    client = FakeClient(lambda request, n: reply({"ASSET_A": 0.5, "ASSET_B": 0.4}))
    monkeypatch.setattr(ClaudeCaller, "_get_client", lambda self: client)
    config = make_config(agents=("llm:decide_every=6,warmup_days=0",), cache=str(tmp_path / "cache"))
    market = FakeMarket()
    session = open_session(config, market, store, tmp_path)
    for _ in range(6):
        market.advance(1)
        session.poll()
    assert len(client.calls) == 1
    market.advance(12)  # the runner was down for 12 bars
    again = open_session(config, market, store, tmp_path)
    assert again.bars_processed == 18 and len(client.calls) == 3  # decisions at bars 7 and 13, made now


def test_without_a_results_file_every_stored_bar_counts_as_traded(store, tmp_path, monkeypatch):
    client = FakeClient(lambda request, n: reply({"ASSET_A": 0.5}))
    monkeypatch.setattr(ClaudeCaller, "_get_client", lambda self: client)
    config = make_config(agents=("llm:decide_every=6,warmup_days=0",), cache=str(tmp_path / "cache"))
    market = FakeMarket(now=GO_LIVE + 20 * H + AFTER)
    session = open_session(config, market, store, tmp_path, write=False)
    assert session.bars_processed == 20 and client.calls == []
    assert OFFLINE_MISS in llm_result(session.payload(), "Claude")["extra"]["issues"]


def test_a_stopped_llm_caller_is_reported_once(store, tmp_path, monkeypatch):
    client = FakeClient(lambda request, n: ApiError(401))
    monkeypatch.setattr(ClaudeCaller, "_get_client", lambda self: client)
    config = make_config(agents=("buy_and_hold", "llm:decide_every=2,warmup_days=0"), cache="none")
    market = FakeMarket()
    session = open_session(config, market, store, tmp_path)
    for _ in range(5):
        market.advance(1)
        session.poll()
    live = read(session)["live"]
    assert live["status"] == "running"
    assert live["message"].startswith("Claude(opus-5-5,every=2,warmup_days=0): LLM calls stopped (Claude API error 401")
    assert live["message"].endswith("; restart the runner to retry")
    assert sum("LLM calls stopped" in issue for issue in live["issues"]) == 1


# --- 2. history that failed to download at load is fetched later, and the session rebuilt -----------------

def test_missing_history_is_backfilled_and_the_session_rebuilt(store, tmp_path):
    market = FakeMarket(now=GO_LIVE + 3 * H + AFTER)
    first = 24 * 15 - 45
    for s in SYMBOLS:  # the store only has the latest 48 bars
        store.upsert("1h", market.candles[s][first:first + 48])
    market.error = data.BinanceError("Giving up after 6 attempts: HTTP 502")
    config = make_config(agents=("buy_and_hold", "sma_crossover:fast=5,slow=20", "dual_momentum"))
    session = open_session(config, market, store, tmp_path)
    assert session.status == "error" and session.sim.n_bars == 48 and session.bars_processed == 3

    market.error = None
    market.advance(1)
    assert session.poll() == 1
    assert session.sim.n_bars == 240 + 4 and session.bars_processed == 4 and session.status == "running"
    assert any("rebuilt the session" in issue for issue in session.issues)
    restart = open_session(config, market, store, tmp_path)
    assert without_clock(read(restart)) == without_clock(read(session))
    assert restart.sim.result().to_dict() == session.sim.result().to_dict()
    market.advance(1)
    calls = len(market.calls)
    session.poll()
    assert market.calls[calls:] and all(call[2] > GO_LIVE for call in market.calls[calls:])  # no head refetch


# --- 3. a fast local clock never takes a forming bar ---------------------------------------------------------

def test_a_clock_running_19_seconds_fast_never_takes_the_forming_bar(store, tmp_path):
    market = FakeMarket()
    session = open_session(make_config(), market, store, tmp_path)
    market.now = GO_LIVE + H - 10_000  # 10 s before the first bar closes...
    market.skew = 19_000  # ...but the session's clock says it closed 9 s ago
    assert session.poll() == 0
    assert store.coverage("AAA", "1h")[1] == GO_LIVE - H
    assert all(call[5] <= call[4] for call in market.calls)  # never asks for bars closed after the true time
    market.now = GO_LIVE + H + AFTER - market.skew
    assert session.poll() == 1
    assert store.load("AAA", "1h", GO_LIVE, GO_LIVE + H) == [market.candles["AAA"][24 * 15]]


# --- 4. live start with a symbol Binance doesn't know saves nothing ---------------------------------------

def start_args(tmp_path, *extra):
    return ["live", "start", "x", "--symbols", "AAA", "BBB", "--agents", "buy_and_hold", "--warmup-days", "1",
            "--db", str(tmp_path / "m.db"), "--live-dir", str(tmp_path / "live"), "--results", str(tmp_path / "res"),
            *extra]


def test_start_with_an_invalid_symbol_fails_without_saving(tmp_path, monkeypatch, capsys):
    def invalid(symbol, interval, start, end, now_ms):
        raise data.BinanceError('HTTP 400 for {...}: {"code":-1121,"msg":"Invalid symbol."}')

    monkeypatch.setattr(data, "fetch_klines", invalid)
    assert main(start_args(tmp_path)) == 2
    err = capsys.readouterr().err
    assert err.startswith("error: cannot download AAA, BBB from Binance: BinanceError: HTTP 400") and "Invalid" in err
    assert not (tmp_path / "live" / "x.json").exists() and not (tmp_path / "res").exists()


def test_start_during_an_outage_saves_with_a_warning(tmp_path, monkeypatch, capsys):
    def down(symbol, interval, start, end, now_ms):
        raise data.BinanceError("Giving up after 6 attempts for {...}: HTTP 502")

    monkeypatch.setattr(data, "fetch_klines", down)
    assert main(start_args(tmp_path)) == 0
    out = capsys.readouterr().out
    assert "warning: could not download all history yet" in out and "rebuilds the session once it has it" in out
    assert (tmp_path / "live" / "x.json").exists()
    assert json.loads((tmp_path / "res" / "live-x.json").read_text())["live"]["status"] == "error"


def test_replacing_an_existing_session_with_a_bad_symbol_keeps_the_old_one(tmp_path, monkeypatch, capsys):
    market = FakeMarket()
    monkeypatch.setattr(data, "fetch_klines", market)
    monkeypatch.setattr(commands, "now_ms", market.clock)
    assert main(start_args(tmp_path)) == 0
    before = (tmp_path / "live" / "x.json").read_text(), (tmp_path / "res" / "live-x.json").read_text()
    market.error = data.BinanceError("HTTP 400 for {...}: Invalid symbol.")
    replacing = start_args(tmp_path, "--replace")
    replacing[replacing.index("AAA"):replacing.index("BBB") + 1] = ["NOPEUSDT"]
    assert main(replacing) == 2
    assert ((tmp_path / "live" / "x.json").read_text(), (tmp_path / "res" / "live-x.json").read_text()) == before


# --- 5. the runner never writes results for a config that changed on disk ------------------------------------

def run_loop(tmp_path, store, market, until, on_wait):
    stop = threading.Event()

    def wait(seconds):
        market.now += round(seconds * 1000) or 1
        on_wait()
        if market.now >= until:
            stop.set()

    logs = []
    run_forever(None, store=store, live_dir=tmp_path / "live", results_dir=tmp_path / "results", fetch=market,
                clock=market.clock, stop=stop, wait=wait, log=logs.append, rescan_seconds=10**6)
    return logs


def test_a_replaced_config_is_reloaded_before_the_next_poll(tmp_path, store):
    save_config(make_config(), tmp_path / "live")
    market = FakeMarket()
    path = tmp_path / "results" / "live-s1.json"
    seen = []

    def replace_config():
        seen.append(json.loads(path.read_text())["starting_cash"])
        if market.now >= GO_LIVE + 30 * 60_000 and not any(c == 500.0 for c in seen):
            save_config(make_config(cash=500), tmp_path / "live", replace=True)
            os.utime(tmp_path / "live" / "s1.json", ns=(1, 1))  # a distinct mtime, however coarse the clock

    logs = run_loop(tmp_path, store, market, GO_LIVE + 2 * H, replace_config)
    results = json.loads(path.read_text())
    assert results["starting_cash"] == 500.0 and results["live"]["bars_processed"] == 1
    assert sum(line.startswith(("s1: waiting", "s1: replayed")) for line in logs) == 2
    assert seen[seen.index(500.0):] == [500.0] * len(seen[seen.index(500.0):])  # never back to the old config


def test_a_deleted_config_stops_the_session_before_the_next_poll(tmp_path, store):
    save_config(make_config(), tmp_path / "live")
    market = FakeMarket()

    def delete():
        if market.now >= GO_LIVE + 30 * 60_000:
            (tmp_path / "live" / "s1.json").unlink(missing_ok=True)

    logs = run_loop(tmp_path, store, market, GO_LIVE + 2 * H, delete)
    assert "s1: config removed; stopped" in logs
    assert json.loads((tmp_path / "results" / "live-s1.json").read_text())["live"]["bars_processed"] == 0


# --- 6. a bar with invalid prices is skipped, live and on restart --------------------------------------------

def test_an_invalid_bar_is_skipped_live_and_on_restart(store, tmp_path):
    market = FakeMarket(now=GO_LIVE + 2 * H + AFTER)
    session = open_session(make_config(), market, store, tmp_path)
    bad = 24 * 15 + 2
    market.candles["AAA"][bad] = replace(market.candles["AAA"][bad], high=1.0, low=2.0)
    market.advance(3)
    assert session.poll() == 2 and session.bars_processed == 4 and session.status == "running"
    (issue,) = [i for i in session.issues if "invalid prices" in i]
    assert "skipped bar time 2026-01-16 02:00 UTC: invalid prices for AAA" in issue
    market.advance(1)
    assert session.poll() == 1 and len([i for i in session.issues if "invalid prices" in i]) == 1
    restart = open_session(make_config(), market, store, tmp_path)
    assert restart.sim.result().to_dict() == session.sim.result().to_dict()
