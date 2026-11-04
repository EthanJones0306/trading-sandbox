"""Markets with closures (daily stock bars): calendar, lookbacks, annualisation, benchmark, schedules."""
import datetime as dt
import json

import pytest

from sandbox import cli
from sandbox.agents import make_agent
from sandbox.data import CandleStore, generate_gbm
from sandbox.data.intervals import calendar
from sandbox.portfolio import WeightStrategy
from sandbox.portfolio.risk import annualization
from sandbox.replay import Simulation, run_backtest
from sandbox.types import Agent

HOUR, DAY = 3_600_000, 86_400_000
START = int(dt.datetime(2024, 1, 1, tzinfo=dt.UTC).timestamp() * 1000)  # a Monday


def weekday_bars(symbols=("SPY", "TLT"), days=600, seed=2):
    """Daily bars with weekends removed, like a stock exchange (no holidays)."""
    raw = generate_gbm(list(symbols), days, "1d", start_ms=START, seed=seed, annual_vol=0.2)
    keep = [i for i, c in enumerate(raw[symbols[0]]) if dt.datetime.fromtimestamp(c.open_time / 1000, dt.UTC).weekday() < 5]
    return {s: [raw[s][i] for i in keep] for s in symbols}


def test_calendar_measures_hourly_and_weekday_daily_bars():
    assert calendar([i * HOUR for i in range(500)]) == (24.0, 8760.0)
    per_day, per_year = calendar([c.open_time for c in weekday_bars()["SPY"]])
    assert per_day == 1.0 and 259 < per_year < 263  # 5/7 of 365.25; real data with holidays gives ~252
    with pytest.raises(ValueError):
        calendar([0])
    with pytest.raises(ValueError):
        calendar([0, 0])


class Capture(WeightStrategy):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.contexts = []

    def target_weights(self, ctx):
        self.contexts.append(ctx)
        return None


def test_monday_bars_still_count_as_one_day_and_annualise_on_trading_days():
    data = weekday_bars()
    agent = Capture(rebalance_every=1)
    per_day, per_year = calendar([c.open_time for c in data["SPY"]])
    sim = Simulation(data, [agent], bars_per_year=per_year)
    sim.run()
    mondays = [c for c in agent.contexts if dt.datetime.fromtimestamp(c.market.time / 1000, dt.UTC).weekday() == 0]
    assert mondays and all(c.bars_per_day == 1.0 for c in mondays)  # not 1/3 because of the weekend
    assert all(annualization(c) == per_year for c in agent.contexts)


class Peek(Agent):
    def __init__(self):
        super().__init__()
        self.seen = []

    def decide(self, market, portfolio):
        self.seen.append((market.bars_per_day, market.bars_per_year))
        return []


def test_snapshots_carry_the_calendar():
    data = generate_gbm(["A", "B"], 50, "1h")
    peek = Peek()
    run_backtest(data, [peek], bars_per_year=8760)
    assert set(peek.seen) == {(24.0, 8760)}


def test_single_symbol_benchmark():
    data = weekday_bars()
    result = run_backtest(data, [make_agent("buy_and_hold")], bars_per_year=252, benchmark="SPY")
    spy = data["SPY"]
    assert result.benchmark_symbol == "SPY"
    assert result.benchmark_curve[-1][1] == pytest.approx(10_000 * spy[-1].close / spy[0].close)
    assert result.to_dict()["benchmark_symbol"] == "SPY"
    with pytest.raises(ValueError, match="not one of the symbols"):
        run_backtest(data, [make_agent("buy_and_hold")], bars_per_year=252, benchmark="QQQ")


def store_with(tmp_path, data, interval="1d"):
    db = tmp_path / "m.db"
    with CandleStore(db) as store:
        for series in data.values():
            store.upsert(interval, series)
    return db


def test_cli_on_daily_stock_bars_decides_daily_and_uses_the_spy_benchmark(tmp_path, capsys):
    db = store_with(tmp_path, weekday_bars())
    out = tmp_path / "r.json"
    code = cli.main(["run", "--symbols", "SPY", "TLT", "--interval", "1d", "--start", "2024-01-01",
                     "--end", "2025-08-01", "--db", str(db), "--benchmark", "spy", "--fee-bps", "1",
                     "--slippage-bps", "2", "--agents", "dual_momentum", "sma_trend:rebalance_every=5",
                     "swarm:allocator=momentum", "--swarm-specialists", "dual_momentum", "sma_trend",
                     "--out", str(out)])
    assert code == 0
    printed = capsys.readouterr().out
    assert "benchmark (hold SPY)" in printed
    result = json.loads(out.read_text())
    assert result["benchmark_symbol"] == "SPY" and result["run"]["benchmark"] == "SPY"
    every = {a["name"]: a["extra"]["policy"]["every"] for a in result["agents"]}
    assert every == {"DualMomentum": 1, "SMATrend(rebalance_every=5)": 5, "Swarm(momentum)": 1}


def test_cli_llm_agent_on_daily_bars_decides_daily_unless_set():
    from types import SimpleNamespace
    args = SimpleNamespace(llm_model=None, llm_effort="medium", llm_cache="none", fee_bps=1.0, slippage_bps=2.0,
                           swarm_specialists=None, llm_provider="anthropic")
    agents = cli.daily_schedules([cli.build_agent("llm", args), cli.build_agent("llm:decide_every=3", args)],
                                 ["llm", "llm:decide_every=3"], 1.0, args)
    assert [a.decide_every for a in agents] == [1, 3]
    assert agents[0].name == "Claude(opus-5-5,every=1)"


def test_cli_hourly_crypto_keeps_its_defaults(tmp_path):
    data = generate_gbm(["BTCUSDT", "ETHUSDT"], 24 * 40, "1h", start_ms=START)
    db = store_with(tmp_path, data, "1h")
    out = tmp_path / "r.json"
    assert cli.main(["run", "--symbols", "BTCUSDT", "ETHUSDT", "--start", "2024-01-01", "--end", "2024-02-09",
                     "--db", str(db), "--agents", "dual_momentum", "--out", str(out)]) == 0
    result = json.loads(out.read_text())
    assert result["agents"][0]["extra"]["policy"]["every"] == 24 and result["benchmark_symbol"] is None


def test_cli_rejects_a_benchmark_outside_the_symbols(tmp_path, capsys):
    db = store_with(tmp_path, weekday_bars())
    code = cli.main(["run", "--symbols", "SPY", "TLT", "--interval", "1d", "--start", "2024-01-01",
                     "--end", "2025-01-01", "--db", str(db), "--benchmark", "QQQ", "--agents", "buy_and_hold"])
    assert code == 2 and "--benchmark QQQ" in capsys.readouterr().err


def test_cli_download_from_tiingo(tmp_path, monkeypatch, capsys):
    from sandbox import data

    calls = []

    def fake_download(store, symbols, interval, start, end, session=None, log=print, source="binance"):
        calls.append((list(symbols), interval, source))
        return {}

    monkeypatch.setattr(data, "download", fake_download)
    assert cli.main(["download", "--symbols", "SPY", "TLT", "--interval", "1d", "--start", "2007-01-01",
                     "--end", "2026-11-01", "--source", "tiingo", "--db", str(tmp_path / "m.db")]) == 0
    assert calls == [(["SPY", "TLT"], "1d", "tiingo")]


def test_cli_reports_tiingo_errors_cleanly(tmp_path, monkeypatch, capsys):
    from sandbox import data

    def boom(*a, **k):
        raise data.TiingoError("HTTP 404 from Tiingo NOPE: Ticker not found")

    monkeypatch.setattr(data, "download", boom)
    assert cli.main(["download", "--symbols", "NOPE", "--interval", "1d", "--start", "2024-01-01",
                     "--end", "2024-02-01", "--source", "tiingo", "--db", str(tmp_path / "m.db")]) == 2
    assert "Ticker not found" in capsys.readouterr().err


def test_cli_warmup_days_lets_strategies_see_history_before_start(tmp_path):
    db = store_with(tmp_path, weekday_bars(days=700))
    def run(warmup):
        out = tmp_path / f"r{warmup}.json"
        assert cli.main(["run", "--symbols", "SPY", "TLT", "--interval", "1d", "--start", "2025-01-01",
                         "--end", "2025-11-01", "--db", str(db), "--warmup-days", str(warmup),
                         "--agents", "sma_trend", "--benchmark", "SPY", "--out", str(out)]) == 0
        return json.loads(out.read_text())
    cold, warm = run(0), run(120)
    # same scoring window and benchmark either way
    assert cold["start_time"] == warm["start_time"] == START + 366 * DAY  # 2025-01-01
    assert cold["benchmark"] == warm["benchmark"]
    first_fill = lambda r: min((f["time"] for f in r["agents"][0]["fills"]), default=None)
    # with history the 50-day average is ready at once; without it the strategy waits ~50 days
    assert first_fill(warm) < first_fill(cold) - 30 * DAY



# --- regressions from the review -------------------------------------------------------

def test_warmup_counts_trading_days_on_stock_data(tmp_path):
    db = store_with(tmp_path, weekday_bars(days=700))
    out = tmp_path / "w.json"
    assert cli.main(["run", "--symbols", "SPY", "TLT", "--interval", "1d", "--start", "2025-01-01",
                     "--end", "2025-11-01", "--db", str(db), "--warmup-days", "50",
                     "--agents", "inverse_vol:lookback_days=45", "--out", str(out)]) == 0
    fills = json.loads(out.read_text())["agents"][0]["fills"]
    # inverse_vol invests as soon as it has 46 daily closes. A 50-day warmup now means 50
    # trading days, so it buys on the first bar (filled at the next open); counted as calendar
    # days (the old behaviour) it would only have had ~35 closes and waited about two weeks.
    assert fills and fills[0]["time"] <= START + 366 * DAY + 3 * DAY


def test_tiingo_download_refreshes_the_whole_stored_history(tmp_path, monkeypatch):
    from sandbox import data
    from sandbox.types import Candle

    requested = []

    def fake_fetch(symbol, start_ms, end_ms, **kw):
        requested.append((start_ms, end_ms))
        return [Candle(symbol, START + i * DAY, 99, 99, 99, 99, 1) for i in range(10) if start_ms <= START + i * DAY < end_ms]

    monkeypatch.setattr(data, "fetch_daily", fake_fetch)
    with CandleStore(tmp_path / "m.db") as store:
        store.upsert("1d", [Candle("SPY", START + i * DAY, 100, 100, 100, 100, 1) for i in range(7)])
        data.download(store, ["SPY"], "1d", START + 5 * DAY, START + 10 * DAY, source="tiingo", log=lambda m: None)
        closes = [c.close for c in store.load("SPY", "1d")]
    assert requested == [(START, START + 10 * DAY)]  # refetched from the first stored bar
    assert closes == [99] * 10  # one consistent adjustment, no fake jump


def test_one_odd_early_gap_does_not_fix_bars_per_day():
    peek = Peek()
    sim = Simulation({"A": []}, [peek], bars_per_year=8760)
    from sandbox.types import Candle
    times = [0, 2 * HOUR] + [2 * HOUR + i * HOUR for i in range(1, 80)]
    for t in times:
        sim.append({"A": Candle("A", t, 10, 11, 9, 10, 1)})
        sim.run()
    per_day = [bpd for bpd, _ in peek.seen]
    assert per_day[1] == 12.0 and per_day[-1] == 24.0  # recovers as more bars arrive


def test_calendar_short_weekday_series_and_one_missing_crypto_bar():
    assert calendar([0, DAY, 4 * DAY])[0] == 1.0  # Thu, Fri, Mon: still daily bars
    hourly = [i * HOUR for i in range(10_000)]
    gappy = hourly[:5000] + hourly[5001:]
    assert calendar(hourly)[1] == 8760.0
    assert abs(calendar(gappy)[1] - 8760.0) < 1.0  # same 365-day year convention


def test_live_sessions_use_the_same_daily_schedule_as_backtests():
    from sandbox.live.config import new_config
    from sandbox.live.session import check_agents

    cfg = new_config("d", symbols=["BTCUSDT"], interval="1d", agents=["sma_trend", "sma_trend:rebalance_every=3"],
                     now_ms=START)
    a, b = check_agents(cfg)
    assert a.policy.every == 1 and b.policy.every == 3
    hourly = new_config("h", symbols=["BTCUSDT"], interval="1h", agents=["sma_trend"], now_ms=START)
    assert check_agents(hourly)[0].policy.every == 24
