"""`python -m sandbox live ...` end to end, with a fake Binance and clock (monkeypatched)."""
import json
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from sandbox import data
from sandbox.cli import main
from sandbox.live import commands
from tests.test_live_session import GO_LIVE, H, FakeMarket


@pytest.fixture
def market(monkeypatch):
    m = FakeMarket()
    monkeypatch.setattr(data, "fetch_klines", m)
    monkeypatch.setattr(commands, "now_ms", m.clock)
    return m


@pytest.fixture
def paths(tmp_path):
    return ["--db", str(tmp_path / "m.db"), "--live-dir", str(tmp_path / "live"), "--results", str(tmp_path / "res")]


def start(paths, name="demo", *extra):
    return main(["live", "start", name, "--symbols", "aaa", "BBB", "--agents", "buy_and_hold", "sma_trend",
                 "--warmup-days", "10", *extra, *paths])


def test_start_writes_config_and_a_waiting_results_file(market, paths, tmp_path, capsys):
    assert start(paths, "demo", "--cash", "2500", "--fee-bps", "4") == 0
    out = capsys.readouterr().out
    assert "Live session 'demo' saved to" in out and "agents: BuyAndHold, SMATrend" in out
    assert "history: 240 bars (10 days before go-live)" in out
    assert "trading starts with the bar opening 2026-01-16 00:00 UTC" in out
    assert "python -m sandbox live run --all" in out and "docker compose up -d" in out
    config = json.loads((tmp_path / "live" / "demo.json").read_text())
    assert config["symbols"] == ["AAA", "BBB"] and config["started_at"] == GO_LIVE and config["cash"] == 2500.0
    assert config["fee_bps"] == 4.0 and config["llm"]["model"] == "claude-opus-5-5"
    results = json.loads((tmp_path / "res" / "live-demo.json").read_text())
    assert results["live"]["status"] == "waiting" and results["agents"] == []
    assert results["run"]["command"] == "live"


def test_start_with_an_llm_agent_shows_its_budget(market, paths, tmp_path, capsys):
    code = main(["live", "start", "ai", "--symbols", "AAA", "BBB", "--agents", "llm:max_calls=30",
                 "--llm-provider", "gemini", "--llm-cache", str(tmp_path / "cache"), *paths])
    assert code == 0
    assert "at most 30 gemini (gemini-3.8-flash) API calls" in capsys.readouterr().out
    llm = json.loads((tmp_path / "live" / "ai.json").read_text())["llm"]
    assert llm == {"provider": "gemini", "model": "gemini-3.8-flash", "effort": "medium", "base_url": None,
                   "json_mode": "schema", "cache": str(tmp_path / "cache")}


@pytest.mark.parametrize("argv, message", [
    (["live", "start", "x", "--symbols", "AAA", "--agents", "nope"], "unknown agent 'nope'"),
    (["live", "start", "x", "--symbols", "AAA", "--agents", "buy_and_hold", "buy_and_hold"], "unique"),
    (["live", "start", "Bad Name", "--symbols", "AAA", "--agents", "buy_and_hold"], "bad session name"),
    (["live", "start", "x", "--symbols", "AA/A", "--agents", "buy_and_hold"], "bad symbols"),
    (["live", "start", "x", "--symbols", "AAA", "--agents", "buy_and_hold", "--interval", "7m"], "Unknown interval"),
    (["live", "start", "x", "--symbols", "AAA", "--agents", "buy_and_hold", "--cash", "0"], "--cash must be > 0"),
    (["live", "start", "x", "--symbols", "AAA", "--agents", "llm", "--llm-provider", "openrouter"], "explicit model"),
])
def test_start_errors(market, paths, tmp_path, capsys, argv, message):
    assert main([*argv, *paths]) == 2
    err = capsys.readouterr().err
    assert err.startswith("error:") and message in err
    assert not (tmp_path / "live").exists() and market.calls == []


def test_start_refuses_an_existing_name_unless_replacing(market, paths, tmp_path, capsys):
    assert start(paths) == 0
    assert start(paths) == 2
    assert "already exists" in capsys.readouterr().err
    market.advance(3)
    assert start(paths, "demo", "--replace") == 0
    assert json.loads((tmp_path / "live" / "demo.json").read_text())["started_at"] == GO_LIVE + 3 * H


def test_run_once_catches_up_and_list_shows_it(market, paths, tmp_path, capsys):
    assert start(paths) == 0
    market.advance(5)
    assert main(["live", "run", "--all", "--once", *paths]) == 0
    assert "demo: replayed 5 bar(s) since go-live, best " in capsys.readouterr().out
    results = json.loads((tmp_path / "res" / "live-demo.json").read_text())
    assert results["n_bars"] == 5 and results["live"]["status"] == "running"

    assert main(["live", "list", *paths[2:]]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].split() == ["name", "status", "started", "(UTC)", "last", "bar", "(UTC)", "bars", "best"]
    row = out[2].split()
    assert row[:7] == ["demo", "running", "2026-01-16", "00:00", "2026-01-16", "04:00", "5"]
    best = max(results["agents"], key=lambda a: a["metrics"]["final_equity"])
    assert row[7] == best["name"] and row[8] == f"{best['metrics']['total_return'] * 100:+.2f}%"


def test_list_with_no_sessions_or_no_results(market, paths, tmp_path, capsys):
    assert main(["live", "list", *paths[2:]]) == 0
    assert "No live sessions" in capsys.readouterr().out
    assert start(paths) == 0
    (tmp_path / "res" / "live-demo.json").unlink()
    capsys.readouterr()
    assert main(["live", "list", *paths[2:]]) == 0
    assert capsys.readouterr().out.splitlines()[2].split() == ["demo", "-", "2026-01-16", "00:00", "-", "0", "-"]


@pytest.mark.parametrize("args, message", [
    ([], "name the sessions to run, or pass --all"),
    (["demo", "--all"], "name the sessions to run, or pass --all"),
    (["nope"], "no live session 'nope'"),
    (["--all", "--poll-seconds", "0"], "--poll-seconds must be > 0"),
])
def test_run_argument_errors(market, paths, capsys, args, message):
    assert main(["live", "run", *args, "--once", *paths]) == 2
    assert message in capsys.readouterr().err


def test_run_named_session_once(market, paths, tmp_path, capsys):
    assert start(paths) == 0
    market.advance(2)
    assert main(["live", "run", "demo", "--once", *paths]) == 0
    assert json.loads((tmp_path / "res" / "live-demo.json").read_text())["live"]["bars_processed"] == 2


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_runner_process_waits_for_sessions_and_exits_cleanly_on_a_signal(tmp_path, sig):
    """A real `live run --all` with no sessions (so no network): it waits, then stops on SIGTERM/SIGINT."""
    root = Path(__file__).resolve().parent.parent
    proc = subprocess.Popen(  # run from tmp_path, so no real .env is read
        [sys.executable, "-u", "-m", "sandbox", "live", "run", "--all", "--live-dir", "live", "--results", "res",
         "--db", "m.db"], cwd=tmp_path, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env={"PYTHONPATH": str(root), "PATH": "/usr/bin:/bin"},
    )
    try:
        assert "No live sessions in live yet" in proc.stdout.readline()
        proc.send_signal(sig)
        assert proc.wait(timeout=10) == 0
    finally:
        proc.kill()
    assert proc.stderr.read() == ""
