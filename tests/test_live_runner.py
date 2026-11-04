"""The runner loop, driven by a fake clock. No network, no real sleeping."""
import json
import threading

import pytest

from sandbox import data
from sandbox.data import CandleStore
from sandbox.live import run_forever, save_config
from sandbox.live.runner import GRACE_MS
from tests.test_live_session import AFTER, GO_LIVE, H, FakeMarket, make_config


@pytest.fixture
def store(tmp_path):
    with CandleStore(tmp_path / "market.db") as s:
        yield s


class Loop:
    """Runs run_forever with a fake clock; `wait` advances it and stops after `until`."""

    def __init__(self, tmp_path, market, store, until, on_wait=None):
        self.tmp_path, self.market, self.store, self.until = tmp_path, market, store, until
        self.waits, self.logs, self.on_wait = [], [], on_wait
        self.stop = threading.Event()

    def wait(self, seconds):
        self.waits.append(seconds)
        self.market.now += round(seconds * 1000) or 1
        if self.on_wait:
            self.on_wait(self)
        if self.market.now >= self.until:
            self.stop.set()

    def run(self, names=None, **kw):
        return run_forever(names, store=self.store, live_dir=self.tmp_path / "live",
                           results_dir=self.tmp_path / "results", fetch=self.market, clock=self.market.clock,
                           stop=self.stop, wait=self.wait, log=self.logs.append, **kw)

    def results(self, name="s1"):
        return json.loads((self.tmp_path / "results" / f"live-{name}.json").read_text())


def poll_times(market, symbol="AAA"):
    return [call[4] for call in market.calls if call[0] == symbol]


def test_processes_bars_as_they_become_due(tmp_path, store):
    save_config(make_config(), tmp_path / "live")
    market = FakeMarket()
    loop = Loop(tmp_path, market, store, until=GO_LIVE + 6 * H)
    assert loop.run() == 0
    live = loop.results()["live"]
    assert live["bars_processed"] == 5 and live["status"] == "running"
    # one fetch at load, then one per bar, each just after the bar closed plus the grace period
    assert poll_times(market) == [GO_LIVE + 5 * 60_000] + [GO_LIVE + k * H + GRACE_MS for k in range(1, 6)]
    assert max(loop.waits) <= 30
    assert [line.split(",")[0] for line in loop.logs if ": bar " in line] == [
        f"s1: bar 2026-01-16 0{k}:00 UTC" for k in range(5)]


def test_missing_bar_is_retried_every_poll_seconds(tmp_path, store):
    save_config(make_config(), tmp_path / "live")
    market = FakeMarket()
    market.hidden = {("BBB", GO_LIVE)}  # published late

    def publish(loop):
        if loop.market.now >= GO_LIVE + H + 100_000:
            loop.market.hidden.clear()

    loop = Loop(tmp_path, market, store, until=GO_LIVE + H + 200_000, on_wait=publish)
    loop.run(poll_seconds=30)
    assert loop.results()["live"]["bars_processed"] == 1
    first = GO_LIVE + H + GRACE_MS
    # AAA already has the bar, so only BBB is asked again, every 30 s until it appears
    assert poll_times(market, "BBB")[1:] == [first, first + 30_000, first + 60_000, first + 90_000]


def test_network_errors_are_retried_and_do_not_stop_the_loop(tmp_path, store):
    save_config(make_config(), tmp_path / "live")
    market = FakeMarket()

    def outage(loop):
        loop.market.error = data.BinanceError("HTTP 502") if loop.market.now < GO_LIVE + H + 70_000 else None

    loop = Loop(tmp_path, market, store, until=GO_LIVE + 2 * H, on_wait=outage)
    assert loop.run() == 0
    live = loop.results()["live"]
    assert live["status"] == "running" and live["message"] == "ok" and live["bars_processed"] == 1
    assert live["issues"] and "BinanceError: HTTP 502" in live["issues"][0]
    assert sum("error: BinanceError" in line for line in loop.logs) == 1


def test_stop_flag_exits_cleanly(tmp_path, store):
    save_config(make_config(), tmp_path / "live")
    market = FakeMarket()
    loop = Loop(tmp_path, market, store, until=0)
    loop.stop.set()
    assert loop.run() == 0 and market.calls == [] and loop.waits == []
    loop = Loop(tmp_path, market, store, until=market.now + 1)  # stops during the first wait
    assert loop.run() == 0 and len(loop.waits) == 1
    assert loop.results()["live"]["status"] == "waiting"


def test_once_catches_up_and_returns(tmp_path, store):
    save_config(make_config(), tmp_path / "live")
    market = FakeMarket(now=GO_LIVE + 3 * H + AFTER)
    loop = Loop(tmp_path, market, store, until=10**15)
    assert loop.run(once=True) == 0 and loop.waits == []
    assert loop.results()["live"]["bars_processed"] == 3
    assert loop.logs[0].startswith("s1: replayed 3 bar(s) since go-live, best ")


def test_empty_dir_prints_a_hint_and_picks_up_new_sessions(tmp_path, store):
    market = FakeMarket()

    def create(loop):
        if loop.market.now >= GO_LIVE + 10 * 60_000 and not (tmp_path / "live" / "s1.json").exists():
            save_config(make_config(), tmp_path / "live")

    loop = Loop(tmp_path, market, store, until=GO_LIVE + 2 * H, on_wait=create)
    loop.run(rescan_seconds=300)
    hints = [line for line in loop.logs if "No live sessions" in line]
    assert len(hints) == 1 and "python -m sandbox live start NAME" in hints[0]
    assert loop.results()["live"]["bars_processed"] == 1
    assert max(loop.waits) <= 30


def test_named_sessions_run_alone(tmp_path, store):
    for name in ("s1", "s2"):
        save_config(make_config(name=name), tmp_path / "live")
    market = FakeMarket(now=GO_LIVE + H + AFTER)
    loop = Loop(tmp_path, market, store, until=0)
    loop.run(["s2"], once=True)
    assert sorted(p.name for p in (tmp_path / "results").iterdir()) == ["live-s2.json"]


def test_changed_configs_reload_removed_ones_stop_and_bad_ones_are_reported_once(tmp_path, store):
    live_dir = tmp_path / "live"
    save_config(make_config(), live_dir)
    save_config(make_config(name="gone"), live_dir)
    (live_dir / "broken.json").write_text("{oops")
    market = FakeMarket(now=GO_LIVE + H + AFTER)

    def edit(loop):
        if loop.market.now >= GO_LIVE + H + 400_000 and (live_dir / "gone.json").exists():
            (live_dir / "gone.json").unlink()
            save_config(make_config(cash=500), live_dir, replace=True)

    loop = Loop(tmp_path, market, store, until=GO_LIVE + H + 1_000_000, on_wait=edit)
    loop.run(rescan_seconds=300)
    assert sum("broken: cannot load" in line for line in loop.logs) == 1
    assert "gone: config removed; stopped" in loop.logs
    assert loop.results()["starting_cash"] == 500.0
    assert sum(line.startswith("s1: replayed") for line in loop.logs) == 2
