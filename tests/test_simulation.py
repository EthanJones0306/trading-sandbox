"""The steppable engine behind backtests and live trading."""
import pytest

from sandbox.agents import make_agent
from sandbox.data import bars_per_year, generate_gbm
from sandbox.replay import Simulation, run_backtest
from sandbox.swarm import build_swarm
from sandbox.types import Agent, Candle

BPY = bars_per_year("1h")


def agents():
    return [make_agent("buy_and_hold"), make_agent("sma_crossover"), make_agent("dual_momentum"),
            make_agent("rsi_reversion"), build_swarm("momentum", ["dual_momentum", "macd_trend"])]


def candles(n=24 * 80, seed=6):
    return generate_gbm(["AAA", "BBB"], n, "1h", seed=seed)


def bar_at(data, i):
    return {s: series[i] for s, series in data.items()}


def test_feeding_bars_one_at_a_time_matches_a_backtest():
    data = candles()
    batch = run_backtest(data, agents(), bars_per_year=BPY)
    first = 100
    sim = Simulation({s: v[:first] for s, v in data.items()}, agents(), bars_per_year=BPY)
    sim.run()
    for i in range(first, len(data["AAA"])):
        sim.append(bar_at(data, i))
        sim.run()
    live = sim.result()
    for a, b in zip(batch.agents, live.agents):
        assert a.name == b.name and a.fills == b.fills and a.equity_curve == b.equity_curve
        assert a.metrics == b.metrics
    assert batch.benchmark == live.benchmark and batch.benchmark_curve == live.benchmark_curve


def test_history_before_start_index_is_visible_but_not_traded():
    data = candles()
    start = 24 * 60  # 60 days of history so 50-day averages are ready on day one
    strategy = make_agent("sma_trend")
    sim = Simulation(data, [strategy], bars_per_year=BPY, start_index=start)
    sim.step()
    # it could evaluate its 20/50-day signal on the first live bar because it saw the history
    assert strategy.last_targets is not None
    sim.run()
    result = sim.result()
    agent = result.agents[0]
    assert result.start_time == data["AAA"][start].open_time and result.n_bars == len(data["AAA"]) - start
    assert agent.equity_curve[0] == (data["AAA"][start].open_time, 10_000.0)
    assert agent.fills and all(f.time > data["AAA"][start].open_time for f in agent.fills)
    assert result.benchmark_curve[0] == (data["AAA"][start].open_time, 10_000.0)


def test_without_history_the_same_strategy_has_to_wait():
    data = candles()
    strategy = make_agent("sma_trend")
    sim = Simulation(data, [strategy], bars_per_year=BPY)
    for _ in range(25):
        sim.step()
    assert strategy.last_targets is None  # needs 50 days of closes first


class Peek(Agent):
    def __init__(self):
        super().__init__()
        self.lengths = []

    def decide(self, market, portfolio):
        self.lengths.append(len(market.history("AAA")))
        return []


def test_agents_see_history_and_never_future_bars():
    data = candles(200)
    peek = Peek()
    sim = Simulation({s: v[:150] for s, v in data.items()}, [peek], bars_per_year=BPY, start_index=100)
    sim.run()
    assert peek.lengths == list(range(101, 151))
    sim.append(bar_at(data, 150))
    sim.run()
    assert peek.lengths[-1] == 151


def test_append_validation():
    data = candles(10)
    sim = Simulation(data, [Peek()], bars_per_year=BPY)
    last = data["AAA"][-1]
    with pytest.raises(ValueError, match="one bar for each"):
        sim.append({"AAA": last})
    with pytest.raises(ValueError, match="not after"):
        sim.append(bar_at(data, 9))
    later = last.open_time + 3_600_000
    good = {s: Candle(s, later, 10, 11, 9, 10, 1) for s in ("AAA", "BBB")}
    with pytest.raises(ValueError, match="share one open_time"):
        sim.append({**good, "BBB": Candle("BBB", later + 1, 10, 11, 9, 10, 1)})
    with pytest.raises(ValueError, match="invalid"):
        sim.append({**good, "BBB": Candle("BBB", later, 10, 9, 11, 10, 1)})
    sim.append(good)
    assert sim.n_bars == 11 and sim.last_time == later


def test_result_needs_a_processed_bar_and_step_needs_a_bar():
    data = candles(10)
    sim = Simulation(data, [Peek()], bars_per_year=BPY, start_index=10)
    with pytest.raises(ValueError, match="no bars processed"):
        sim.result()
    with pytest.raises(IndexError):
        sim.step()
    with pytest.raises(ValueError, match="start_index"):
        Simulation(data, [Peek()], bars_per_year=BPY, start_index=11)


def test_empty_history_is_allowed_for_live_sessions():
    sim = Simulation({"AAA": [], "BBB": []}, [Peek()], bars_per_year=BPY)
    assert sim.n_bars == 0 and sim.last_time is None
    data = candles(5)
    for i in range(5):
        sim.append(bar_at(data, i))
    sim.run()
    assert sim.result().n_bars == 5


class BadSummary(Agent):
    def decide(self, market, portfolio):
        return []

    def summary(self):
        raise RuntimeError("summary broke")


def test_summary_errors_appear_once_per_result():
    sim = Simulation(candles(10), [BadSummary()], bars_per_year=BPY)
    sim.run()
    first, second = sim.result(), sim.result()
    assert len(first.agents[0].errors) == len(second.agents[0].errors) == 1
    assert "summary broke" in first.agents[0].errors[0]
