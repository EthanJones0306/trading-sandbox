"""The swarm through run_backtest: equivalence with standalone specialists, netting, overlays, end to end."""
import json
import os

import pytest

from sandbox.agents import make_agent
from sandbox.data import CandleStore, bars_per_year, generate_gbm, load_aligned
from sandbox.portfolio.base import WeightStrategy
from sandbox.portfolio.policy import DAY_MS
from sandbox.replay import run_backtest
from sandbox.swarm import DEFAULT_SPECIALISTS, EqualAllocator, Swarm, build_swarm
from sandbox.types import Candle, FillKind

BPY = bars_per_year("1h")
HOUR_MS = 3_600_000
DB = os.path.join(os.path.dirname(__file__), "..", "data", "market.db")


class Scripted(WeightStrategy):
    """Targets from `script(day)`, where day counts the run's days."""

    def __init__(self, script, **kwargs):
        super().__init__(**kwargs)
        self.script = script

    def target_weights(self, ctx):
        return self.script(ctx.bar_index // 24)


def hourly(closes_by_symbol):
    """Flat hourly candles at the given closes."""
    return {
        s: [Candle(s, i * HOUR_MS, c, c, c, c, 1.0) for i, c in enumerate(closes)]
        for s, closes in closes_by_symbol.items()
    }


@pytest.mark.parametrize("key", DEFAULT_SPECIALISTS)
def test_a_one_specialist_swarm_trades_exactly_like_the_specialist(key):
    data = generate_gbm(("AAA", "BBB", "CCC"), 2000, "1h", seed=3)
    alone = make_agent(key)
    swarm = Swarm([make_agent(key)], EqualAllocator())
    result = run_backtest(data, [alone, swarm], bars_per_year=BPY)
    solo, combined = result.agents if result.agents[0].name == alone.name else result.agents[::-1]
    assert solo.fills and combined.fills == solo.fills and combined.equity_curve == solo.equity_curve
    specialist = swarm.specialists[0]
    assert specialist.last_targets == alone.last_targets == swarm.last_targets
    assert specialist.summary()["overlays"] == alone.summary()["overlays"]  # e.g. VolTarget's scale counts
    if key == "vol_target_trend":
        vol_target = alone.summary()["overlays"][0]
        assert vol_target["scaled_down"] + vol_target["scaled_up"] > 0


def test_one_account_nets_opposite_specialists():
    data = hourly({"AAA": [100.0] * 24 * 30})
    every_other_day = lambda day: {"AAA": float(day % 2)}  # noqa: E731
    the_opposite = lambda day: {"AAA": float(1 - day % 2)}  # noqa: E731
    swarm = Swarm(
        [Scripted(every_other_day, name="even"), Scripted(the_opposite, name="odd")], EqualAllocator()
    )
    result = run_backtest(
        data, [swarm, Scripted(every_other_day, name="alone1"), Scripted(the_opposite, name="alone2")],
        bars_per_year=BPY,
    )
    by_name = {r.name: r for r in result.agents}
    combined = by_name["Swarm(equal)"]
    separate = by_name["alone1"].fills + by_name["alone2"].fills
    assert len(combined.fills) == 1  # always half in: bought once
    assert len(separate) > 25
    assert sum(f.fee for f in combined.fills) < sum(f.fee for f in separate) / 10
    assert combined.rejections == [] and combined.errors == []


def test_risk_overlays_apply_to_the_combined_book():
    closes = [100.0 * 0.995**i for i in range(24 * 40)]  # steady fall: about -11% a day
    data = hourly({"AAA": closes, "BBB": [100.0] * len(closes)})
    always_in = lambda day: {"AAA": 1.0}  # noqa: E731
    swarm = Swarm([Scripted(always_in, name="in", max_drawdown=0.05)], EqualAllocator(), max_drawdown=0.2)
    unguarded = Swarm([Scripted(always_in, name="in", max_drawdown=0.05)], EqualAllocator(), name="unguarded")
    result = run_backtest(data, [swarm, unguarded], bars_per_year=BPY)
    by_name = {r.name: r for r in result.agents}
    trips = swarm.summary()["overlays"][0]["trip_times"]
    assert trips and by_name["Swarm(equal)"].errors == []
    first_trip = trips[0]
    sold = [f for f in by_name["Swarm(equal)"].fills if f.kind is FillKind.SPOT_SELL]
    assert sold and sold[0].time == first_trip + HOUR_MS  # the breaker sold everything at the next open
    assert all(f.kind is FillKind.SPOT_BUY for f in by_name["unguarded"].fills)  # the specialist's breaker is unused
    assert by_name["Swarm(equal)"].metrics.final_equity > by_name["unguarded"].metrics.final_equity


def check_end_to_end(data, k):
    """Run equal and momentum swarms; check health, determinism, JSON and no lookahead before bar k."""
    swarms = [build_swarm("equal"), build_swarm("momentum")]
    result = run_backtest(data, swarms, bars_per_year=BPY)
    as_dict = result.to_dict()
    json.dumps(as_dict, allow_nan=False)
    for run, swarm in zip(sorted(result.agents, key=lambda r: r.name), sorted(swarms, key=lambda s: s.name)):
        assert run.name == swarm.name
        assert run.rejections == [] and run.errors == [] and run.fills
        allocations = run.extra["allocations"]
        assert allocations and len(run.extra["reports"]) == 8
        gaps = [b["time"] - a["time"] for a, b in zip(allocations, allocations[1:])]
        # first gap is from bar 1 to bar 168 (167h); after that exactly 7 days on the daily grid
        assert gaps[0] >= 7 * DAY_MS - 3_600_000 and all(gap == 7 * DAY_MS for gap in gaps[1:])
        assert all(sum(a["allocation"].values()) <= 1 + 1e-9 for a in allocations)
    momentum = next(r for r in result.agents if r.name == "Swarm(momentum)")
    assert any(set(a["allocation"].values()) != {0.125} for a in momentum.extra["allocations"])

    assert run_backtest(data, swarms, bars_per_year=BPY).to_dict() == as_dict  # same instances, reset by on_start
    cutoff = data[next(iter(data))][k].open_time
    short = run_backtest({s: bars[:k] for s, bars in data.items()}, [build_swarm("equal"), build_swarm("momentum")],
                         bars_per_year=BPY)
    for full_run, short_run in zip(sorted(result.agents, key=lambda r: r.name),
                                   sorted(short.agents, key=lambda r: r.name)):
        assert short_run.fills
        assert [f for f in full_run.fills if f.time < cutoff] == short_run.fills
        assert full_run.equity_curve[:k] == short_run.equity_curve


def test_end_to_end_on_synthetic_data():
    data = generate_gbm(("AAA", "BBB", "CCC"), 24 * 120, "1h", seed=11, annual_vol=0.8)
    check_end_to_end(data, 24 * 100 + 7)


@pytest.mark.skipif(not os.path.exists(DB), reason="no data/market.db")
def test_end_to_end_on_real_data():
    with CandleStore(DB) as store:
        # The coins this test was written for; others (e.g. a recent listing) would shorten the overlap.
        symbols = [s for s in ("BTCUSDT", "ETHUSDT", "SOLUSDT") if s in store.symbols("1h")]
        if not symbols:
            pytest.skip("no hourly data in data/market.db")
        data = load_aligned(store, symbols, "1h")
    n = len(data[symbols[0]])
    if n < 24 * 120:
        pytest.skip("not enough hourly data in data/market.db")
    check_end_to_end(data, n - 24 * 45 + 5)
