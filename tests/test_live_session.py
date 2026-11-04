"""LiveSession: replay on load, polling, errors, restarts and the results file. No network."""
import json
import os
from dataclasses import replace

import pytest
import requests

from sandbox import data
from sandbox.cli import build_agent
from sandbox.data import CandleStore, generate_gbm, parse_date
from sandbox.live import LiveSession, new_config
from sandbox.live.config import default_llm
from sandbox.live.session import GRACE_MS
from sandbox.llm import ClaudeCaller
from sandbox.replay import Simulation, run_backtest
from sandbox.types import CostModel
from tests.test_agents_llm import FakeClient, reply

H = 3_600_000
T0 = parse_date("2026-01-01")
SYMBOLS = ("AAA", "BBB")
GO_LIVE = T0 + 24 * 15 * H  # sessions in these tests start trading with this bar
AFTER = GRACE_MS + 1  # just late enough after a bar's close for a session to take the bar
AGENTS = ("buy_and_hold", "sma_crossover:fast=5,slow=20", "dual_momentum", "random")


class FakeMarket:
    """Stands in for Binance and fetch_klines: like Binance it has every bar up to `now`, the forming one
    with partial prices; like fetch_klines it drops bars not closed by the `now_ms` it is given."""

    def __init__(self, n=24 * 40, seed=1, now=GO_LIVE + 5 * 60_000):
        self.candles = generate_gbm(list(SYMBOLS), n, "1h", seed=seed, start_ms=T0)
        self.now = now  # the true time
        self.skew = 0  # how far the session's clock runs ahead of the true time
        self.calls = []
        self.error = None
        self.hidden = set()  # (symbol, open_time) not published yet
        self.cheat = False  # ignore the range and now_ms: also return the forming bar

    def __call__(self, symbol, interval, start, end, now_ms):
        self.calls.append((symbol, interval, start, end, self.now, now_ms))
        if self.error is not None:
            raise self.error
        out = []
        for c in self.candles[symbol]:
            if c.open_time > self.now or (symbol, c.open_time) in self.hidden:
                continue
            if c.open_time + H > self.now:  # still forming: Binance shows its prices so far
                c = replace(c, close=c.open, high=c.open, low=c.open)
            if self.cheat or (start <= c.open_time < end and c.open_time + H <= now_ms):
                out.append(c)
        return out

    def clock(self):
        return self.now + self.skew

    def advance(self, hours):
        self.now += hours * H


def make_config(name="s1", agents=AGENTS, warmup_days=10.0, cache="none", **kw):
    return new_config(name, symbols=SYMBOLS, interval="1h", agents=agents, now_ms=GO_LIVE + 5 * 60_000,
                      warmup_days=warmup_days, llm={**default_llm(), "cache": cache}, **kw)


def open_session(config, market, store, tmp_path, logs=None, **kw):
    return LiveSession(config, store, results_dir=tmp_path / "results", fetch=market, clock=market.clock,
                       log=(logs.append if logs is not None else lambda line: None), **kw)


def data_agent(spec):
    return build_agent(spec, make_config().args())


def read(session):
    return json.loads(session.results_path.read_text())


def without_clock(payload):
    """A results payload minus the parts that depend on when it was written."""
    live = {k: v for k, v in payload["live"].items() if k not in ("updated_at", "issues")}
    return {**payload, "live": live}


@pytest.fixture
def store(tmp_path):
    with CandleStore(tmp_path / "market.db") as s:
        yield s


LIVE_KEYS = {"name", "status", "started_at", "interval", "last_bar_time", "next_bar_due", "updated_at",
             "bars_processed", "latest_prices", "message", "issues"}


# --- loading -----------------------------------------------------------------

def test_new_session_downloads_warmup_and_writes_a_waiting_file(store, tmp_path):
    market = FakeMarket()
    config = make_config()
    assert config.started_at == GO_LIVE and config.warmup_start == GO_LIVE - 240 * H
    logs = []
    session = open_session(config, market, store, tmp_path, logs)
    assert session.sim.n_bars == 240 and session.bars_processed == 0 and session.status == "waiting"
    assert {c[2] for c in market.calls} == {config.warmup_start}  # one request per symbol, from warmup start
    assert logs == ["s1: waiting for the first bar (opens 2026-01-16 00:00 UTC)"]

    payload = read(session)
    assert set(payload) == {"symbols", "start_time", "end_time", "n_bars", "starting_cash", "cost", "benchmark",
                            "benchmark_curve", "agents", "run", "live"}
    assert payload["symbols"] == ["AAA", "BBB"] and payload["start_time"] == GO_LIVE
    assert (payload["end_time"], payload["n_bars"], payload["benchmark"]) == (None, 0, None)
    assert payload["agents"] == [] and payload["benchmark_curve"] == [] and payload["starting_cash"] == 10_000.0
    assert payload["cost"] == {"fee_bps": 10.0, "slippage_bps": 5.0, "maintenance_rate": CostModel.maintenance_rate}
    assert payload["run"] == {"created_at": "2026-01-16T00:05:00Z", "command": "live", "interval": "1h",
                              "agents": list(AGENTS), "swarm_specialists": None, "llm_provider": "anthropic",
                              "llm_model": "claude-opus-5-5", "llm_effort": "medium",
                              "benchmark": None}
    live = payload["live"]
    assert set(live) == LIVE_KEYS
    assert live["status"] == "waiting" and live["message"] == "ok" and live["issues"] == []
    assert (live["name"], live["started_at"], live["interval"]) == ("s1", GO_LIVE, "1h")
    assert live["last_bar_time"] is None and live["bars_processed"] == 0
    assert live["next_bar_due"] == GO_LIVE + H and live["updated_at"] == market.now
    last_history = {s: market.candles[s][24 * 15 - 1].close for s in SYMBOLS}
    assert live["latest_prices"] == last_history


def test_replay_on_load_equals_a_backtest_over_the_same_bars(store, tmp_path):
    market = FakeMarket(now=GO_LIVE + 50 * H + AFTER)
    session = open_session(make_config(warmup_days=0), market, store, tmp_path)
    assert session.bars_processed == 50 and session.status == "running"
    bars = {s: [c for c in market.candles[s] if GO_LIVE <= c.open_time < GO_LIVE + 50 * H] for s in SYMBOLS}
    backtest = run_backtest(bars, [data_agent(spec) for spec in AGENTS], bars_per_year=data.bars_per_year("1h"))
    live = session.sim.result()
    for a, b in zip(backtest.agents, live.agents):
        # the live session also decided after the last bar; those orders are pending, not filled
        assert (a.name, a.fills, a.equity_curve, a.metrics) == (b.name, b.fills, b.equity_curve, b.metrics)
    assert backtest.benchmark_curve == live.benchmark_curve


def test_replay_sees_warmup_history_but_trades_from_go_live(store, tmp_path):
    market = FakeMarket(now=GO_LIVE + 30 * H + AFTER)
    config = make_config()
    session = open_session(config, market, store, tmp_path)
    candles = data.load_aligned(store, SYMBOLS, "1h", config.warmup_start, GO_LIVE + 30 * H)
    sim = Simulation(candles, [data_agent(s) for s in AGENTS], bars_per_year=data.bars_per_year("1h"),
                     start_index=240)
    sim.run()
    assert session.sim.result().to_dict() == sim.result().to_dict()
    payload = read(session)
    assert payload["n_bars"] == 30 and payload["start_time"] == GO_LIVE and payload["end_time"] == GO_LIVE + 29 * H
    for agent in payload["agents"]:
        assert agent["equity_curve"][0] == [GO_LIVE, 10_000.0]
        assert all(f["time"] > GO_LIVE for f in agent["fills"])
    assert any(agent["fills"] for agent in payload["agents"])


# --- polling -----------------------------------------------------------------

def test_poll_trades_each_new_closed_bar(store, tmp_path):
    market = FakeMarket()
    logs = []
    session = open_session(make_config(), market, store, tmp_path, logs)
    assert session.poll() == 0  # the first bar has not closed yet
    for hour in range(1, 6):
        market.advance(1)
        assert session.poll() == 1
        assert session.sim.last_time + H <= market.now  # agents only ever see closed bars
        live = read(session)["live"]
        assert live["status"] == "running" and live["bars_processed"] == hour
        assert live["last_bar_time"] == GO_LIVE + (hour - 1) * H
        assert live["next_bar_due"] == GO_LIVE + (hour + 1) * H == session.next_bar_due
        assert live["latest_prices"] == {s: market.candles[s][24 * 15 + hour - 1].close for s in SYMBOLS}
    bar_lines = [line for line in logs if ": bar " in line]
    assert len(bar_lines) == 5 and bar_lines[0].startswith("s1: bar 2026-01-16 00:00 UTC, 1 bars, best ")
    payload = read(session)
    assert payload["n_bars"] == 5 and len(payload["agents"]) == len(AGENTS)


def test_empty_poll_changes_nothing_and_does_not_rewrite(store, tmp_path):
    market = FakeMarket(now=GO_LIVE + 3 * H + AFTER)
    session = open_session(make_config(), market, store, tmp_path)
    before = session.results_path.read_text()
    market.now += 30 * 60_000
    assert session.poll() == 0
    assert session.results_path.read_text() == before


def test_catch_up_poll_trades_several_bars_in_order(store, tmp_path):
    market = FakeMarket(now=GO_LIVE + 2 * H + AFTER)
    session = open_session(make_config(), market, store, tmp_path)
    market.advance(4)
    assert session.poll() == 4 and session.bars_processed == 6


def test_poll_waits_until_every_symbol_has_the_bar(store, tmp_path):
    market = FakeMarket(now=GO_LIVE + 2 * H + AFTER)
    session = open_session(make_config(), market, store, tmp_path)
    late = GO_LIVE + 2 * H
    market.hidden.add(("BBB", late))
    market.advance(1)
    assert session.poll() == 0 and session.status == "running"
    assert store.coverage("AAA", "1h")[1] == late  # AAA's bar is stored, but not traded alone
    market.hidden.clear()
    assert session.poll() == 1 and session.last_bar_time == late and session.issues == []


def test_poll_skips_an_earlier_partial_bar_and_records_an_issue(store, tmp_path):
    market = FakeMarket(now=GO_LIVE + 2 * H + AFTER)
    session = open_session(make_config(), market, store, tmp_path)
    gap = GO_LIVE + 2 * H
    market.hidden.add(("BBB", gap))  # never published
    market.advance(2)
    assert session.poll() == 1 and session.last_bar_time == gap + H
    assert session.sim.n_bars == 240 + 3  # the gap bar was not appended
    (issue,) = read(session)["live"]["issues"]
    assert "skipped 1 bar time(s) missing for some symbols, first 2026-01-16 02:00 UTC" in issue
    # a restart drops the same bar time, so it rebuilds the same state
    again = open_session(make_config(), market, store, tmp_path)
    assert again.sim.result().to_dict() == session.sim.result().to_dict()


@pytest.mark.parametrize("error", [data.BinanceError("HTTP 503 for {...}"), requests.ConnectionError("refused"),
                                   OSError("disk unplugged")])
def test_network_errors_set_error_status_and_recover(store, tmp_path, error):
    market = FakeMarket(now=GO_LIVE + 2 * H + AFTER)
    logs = []
    session = open_session(make_config(), market, store, tmp_path, logs)
    market.error = error
    market.advance(1)
    assert session.poll() == 0
    live = read(session)["live"]
    assert live["status"] == "error" and live["message"] == f"{type(error).__name__}: {error}"
    assert live["bars_processed"] == 2 and len(live["issues"]) == 1
    assert session.poll() == 0 and len(session.issues) == 1  # the same error is recorded once
    assert sum("error:" in line for line in logs) == 1
    market.error = None
    market.advance(1)
    assert session.poll() == 2
    live = read(session)["live"]
    assert live["status"] == "running" and live["message"] == "ok" and live["bars_processed"] == 4


def test_error_while_loading_keeps_going_and_recovers(store, tmp_path):
    market = FakeMarket()
    market.error = data.BinanceError("Giving up after 6 attempts")
    session = open_session(make_config(), market, store, tmp_path)
    assert session.status == "error" and session.sim.n_bars == 0
    assert read(session)["live"]["status"] == "error" and read(session)["agents"] == []
    market.error = None
    market.advance(2)
    assert session.poll() == 2 and session.status == "running" and session.sim.n_bars == 242


def test_a_fetcher_returning_the_forming_bar_cannot_leak_it(store, tmp_path):
    market = FakeMarket(now=GO_LIVE + 3 * H + AFTER)
    market.cheat = True
    session = open_session(make_config(), market, store, tmp_path)
    assert session.sim.last_time == GO_LIVE + 2 * H and store.coverage("AAA", "1h")[1] == GO_LIVE + 2 * H
    market.advance(1)
    session.poll()
    assert session.sim.last_time == GO_LIVE + 3 * H and store.coverage("BBB", "1h")[1] == GO_LIVE + 3 * H


def test_bars_stored_by_someone_else_are_picked_up(store, tmp_path):
    market = FakeMarket()
    session = open_session(make_config(), market, store, tmp_path)

    def stored_elsewhere(first, n):  # e.g. by another session on the same symbols
        for s in SYMBOLS:
            bars = market.candles[s][first:first + n]
            store.upsert("1h", bars)
            market.hidden |= {(s, c.open_time) for c in bars}

    market.advance(2)
    stored_elsewhere(24 * 15, 2)
    assert session.poll() == 2  # before go-live
    market.advance(1)
    stored_elsewhere(24 * 15 + 2, 1)
    assert session.poll() == 1 and session.bars_processed == 3  # and after


# --- restarts ----------------------------------------------------------------

def test_restart_reproduces_identical_results(store, tmp_path):
    market = FakeMarket()
    first = open_session(make_config(), market, store, tmp_path)
    for _ in range(12):
        market.advance(1)
        first.poll()
    written = read(first)
    market.now += 60_000
    second = open_session(make_config(), market, store, tmp_path)
    assert second.bars_processed == 12
    assert without_clock(read(second)) == without_clock(written)
    assert read(second)["live"]["updated_at"] == market.now


def test_llm_agent_replays_from_the_cache_on_restart(store, tmp_path, monkeypatch):
    client = FakeClient(lambda request, n: reply({"ASSET_A": 0.5, "ASSET_B": 0.3}))
    monkeypatch.setattr(ClaudeCaller, "_get_client", lambda self: client)
    config = make_config(agents=("buy_and_hold", "llm:decide_every=6,warmup_days=0"), cache=str(tmp_path / "cache"))
    market = FakeMarket()
    session = open_session(config, market, store, tmp_path)
    for _ in range(24):
        market.advance(1)
        session.poll()
    calls = len(client.calls)
    assert calls == 4
    llm = next(a for a in read(session)["agents"] if a["name"].startswith("Claude"))
    assert llm["extra"]["api_calls"] == calls and llm["fills"]

    again = open_session(config, market, store, tmp_path)
    assert len(client.calls) == calls  # every reply came from the cache
    replayed = next(a for a in read(again)["agents"] if a["name"].startswith("Claude"))
    assert replayed["extra"]["cache_hits"] == calls and replayed["extra"]["api_calls"] == 0
    for key in ("fills", "equity_curve", "metrics"):
        assert replayed[key] == llm[key]
    assert [d["weights"] for d in replayed["extra"]["decisions"]] == [d["weights"] for d in llm["extra"]["decisions"]]


# --- results file --------------------------------------------------------------

def test_results_file_is_replaced_atomically(store, tmp_path, monkeypatch):
    market = FakeMarket(now=GO_LIVE + 2 * H + AFTER)
    session = open_session(make_config(), market, store, tmp_path)
    good = session.results_path.read_text()
    assert json.loads(good)["live"]["status"] == "running"
    assert oct(session.results_path.stat().st_mode & 0o777) == "0o644"

    def broken_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", broken_replace)
    market.advance(1)
    with pytest.raises(OSError):
        session.poll()
    assert session.results_path.read_text() == good
    assert sorted(p.name for p in session.results_path.parent.iterdir()) == ["live-s1.json"]


def test_running_file_has_the_backtest_shape(store, tmp_path):
    market = FakeMarket(now=GO_LIVE + 4 * H + AFTER)
    session = open_session(make_config(), market, store, tmp_path)
    payload = read(session)
    expected = session.sim.result().to_dict()
    assert {k: v for k, v in payload.items() if k not in ("run", "live")} == json.loads(json.dumps(expected))
    assert set(payload["live"]) == LIVE_KEYS and payload["live"]["status"] == "running"
    assert "API_KEY" not in session.results_path.read_text()
