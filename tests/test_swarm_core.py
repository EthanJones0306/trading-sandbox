"""Swarm unit tests with scripted specialists and allocators, called bar by bar; plus describe and build_swarm."""
import json
import math

import pytest

from sandbox.agents import DualMomentum, MACDTrend, RiskParity, SMATrend, VolTargetTrend, make_agent
from sandbox.portfolio.base import Context, WeightStrategy
from sandbox.portfolio.policy import DAY_MS
from sandbox.portfolio.risk import DrawdownBreaker, VolTarget
from sandbox.swarm import (
    DEFAULT_SPECIALISTS, DESCRIPTIONS, Allocator, EqualAllocator, MomentumAllocator, Swarm, build_swarm, describe,
)
from tests.agent_fakes import FakeMarket, portfolio

SYMBOLS = ("A", "B")


class DayMarket(FakeMarket):
    """FakeMarket with one bar per day."""

    @property
    def time(self) -> int:
        return self.index * DAY_MS


class Scripted(WeightStrategy):
    """Targets from `script(day)`; None keeps the previous targets."""

    def __init__(self, script, **kwargs):
        super().__init__(**kwargs)
        self.script = script

    def target_weights(self, ctx):
        return self.script(ctx.bar_index)


class Fixed(Allocator):
    """Returns `script(day)` and records the days it was called on."""

    label = "fixed"

    def __init__(self, script):
        self.script = script
        self.calls = []

    def reset(self):
        self.calls = []

    def allocate(self, ctx, reports):
        self.calls.append(ctx.bar_index)
        return self.script(ctx.bar_index)


def ctx_at(day, closes):
    return Context(DayMarket(closes, day), portfolio(1000.0), bars_per_day=1.0, bar_index=day)


def flat(n_days=40):
    return {s: [100.0] * n_days for s in SYMBOLS}


def started(swarm, symbols=SYMBOLS):
    swarm.on_start(symbols)
    return swarm


def test_combined_weights_are_the_allocation_weighted_sum():
    a = Scripted(lambda day: {"A": 0.5}, name="a")
    b = Scripted(lambda day: {"A": 0.33, "B": 0.33}, name="b")
    swarm = started(Swarm([a, b], Fixed(lambda day: {"a": 0.6, "b": 0.4})))
    weights = swarm.target_weights(ctx_at(1, flat()))
    assert weights == pytest.approx({"A": 0.6 * 0.5 + 0.4 * 0.33, "B": 0.4 * 0.33})
    assert swarm.allocation == {"a": 0.6, "b": 0.4}
    assert a.last_targets == {"A": 0.5, "B": 0.0}


def test_allocation_is_held_between_allocations_while_specialists_update_daily():
    a = Scripted(lambda day: {"A": day / 100}, name="a")
    allocator = Fixed(lambda day: {"a": 1.0 - day / 100})
    swarm = started(Swarm([a], allocator, allocate_every_days=7))
    combined = {day: swarm.target_weights(ctx_at(day, flat()))["A"] for day in range(1, 23)}
    assert allocator.calls == [1, 8, 15, 22]
    for day, value in combined.items():
        allocated_on = max(d for d in allocator.calls if d <= day)
        assert value == pytest.approx((1.0 - allocated_on / 100) * day / 100)
    assert [entry["time"] for entry in swarm.history] == [day * DAY_MS for day in allocator.calls]


def test_fractional_and_daily_cadence():
    allocator = Fixed(lambda day: {"a": 1.0})
    swarm = started(Swarm([Scripted(lambda day: {"A": 1.0}, name="a")], allocator, allocate_every_days=1.5))
    for day in range(1, 8):
        swarm.target_weights(ctx_at(day, flat()))
    assert allocator.calls == [1, 3, 5, 7]


def test_none_keeps_the_previous_targets_and_allocation():
    a = Scripted(lambda day: {"A": 1.0} if day == 2 else None, name="a")
    allocator = Fixed(lambda day: {"a": 0.5} if day == 2 else None)
    swarm = started(Swarm([a], allocator, allocate_every_days=1))
    assert swarm.target_weights(ctx_at(1, flat())) == {"A": 0.0, "B": 0.0}  # cash: nothing chosen yet
    assert swarm.allocation == {} and swarm.history == []
    assert swarm.target_weights(ctx_at(2, flat())) == {"A": 0.5, "B": 0.0}
    assert swarm.target_weights(ctx_at(3, flat())) == {"A": 0.5, "B": 0.0}
    assert len(swarm.history) == 1 and allocator.calls == [1, 2, 3]


def test_a_specialist_returning_none_holds_in_its_shadow_book():
    a = Scripted(lambda day: {"A": 1.0} if day == 1 else None, name="a")
    swarm = started(Swarm([a], EqualAllocator()))
    closes = {"A": [100.0, 100.0, 110.0, 121.0], "B": [100.0] * 4}
    for day in (1, 2, 3):
        swarm.target_weights(ctx_at(day, closes))
    assert swarm.books[0].weights == {"A": 1.0, "B": 0.0}
    assert swarm.books[0].equity == pytest.approx((1 - swarm.cost_rate) * 1.21)


def test_shadow_books_charge_the_swarms_cost_rate():
    swarm = Swarm([Scripted(lambda day: {"A": 1.0}, name="a")], EqualAllocator(), cost_rate=0.01)
    swarm.cost_rate = 0.002  # as the CLI does after building an agent
    started(swarm).target_weights(ctx_at(1, flat()))
    assert swarm.books[0].equity == pytest.approx(0.998)


@pytest.mark.parametrize(
    ("shares", "cap", "expected"),
    [
        ({"a": 0.9, "b": 0.3}, 0.5, {"a": 0.5, "b": 0.3}),  # excess to cash
        ({"a": 0.8, "b": 0.8}, None, {"a": 0.5, "b": 0.5}),  # total scaled to 1
        ({"a": 0.9, "b": 0.6}, 0.6, {"a": 0.5, "b": 0.5}),  # capped first, then scaled
        ({"a": 0.2}, None, {"a": 0.2, "b": 0.0}),  # missing names get 0
        ({}, None, {"a": 0.0, "b": 0.0}),
    ],
)
def test_allocation_cap_and_scaling(shares, cap, expected):
    a, b = Scripted(lambda day: {"A": 1.0}, name="a"), Scripted(lambda day: {"B": 1.0}, name="b")
    swarm = started(Swarm([a, b], Fixed(lambda day: shares), max_specialist=cap))
    weights = swarm.target_weights(ctx_at(1, flat()))
    assert swarm.allocation == pytest.approx(expected)
    assert weights == pytest.approx({"A": expected["a"], "B": expected["b"]})


@pytest.mark.parametrize("shares", [{"zz": 0.5}, {"a": -0.1}, {"a": math.nan}, {"a": math.inf}])
def test_bad_allocations_raise(shares):
    swarm = started(Swarm([Scripted(lambda day: {"A": 1.0}, name="a")], Fixed(lambda day: shares)))
    with pytest.raises(ValueError):
        swarm.target_weights(ctx_at(1, flat()))


def test_specialist_weights_are_cleaned_and_shaped_by_its_own_overlays():
    capped = Scripted(lambda day: {"A": 3.0, "B": 1.0}, name="capped", max_weight=0.6)  # scaled to 0.75/0.25, cap
    swarm = started(Swarm([capped], EqualAllocator()))
    assert swarm.target_weights(ctx_at(1, flat())) == pytest.approx({"A": 0.6, "B": 0.25})
    with pytest.raises(ValueError, match="unknown symbol"):
        started(Swarm([Scripted(lambda day: {"Z": 1.0})], EqualAllocator())).target_weights(ctx_at(1, flat()))


def test_specialist_force_is_not_used():
    breaker = Scripted(lambda day: {"A": 1.0}, name="b", max_drawdown=0.01)
    swarm = started(Swarm([breaker], EqualAllocator()))
    assert isinstance(breaker.overlays[0], DrawdownBreaker)
    closes = {"A": [100.0 * 0.9**day for day in range(10)], "B": [100.0] * 10}
    for day in range(1, 10):
        assert swarm.target_weights(ctx_at(day, closes)) == {"A": 1.0, "B": 0.0}
    assert breaker.overlays[0].trip_times == []


def test_reports_and_summary_are_strict_json():
    a = Scripted(lambda day: {"A": 0.5 * (day % 2)}, name="a")
    b = Scripted(lambda day: {"B": 1.0}, name="b")
    swarm = started(Swarm([a, b], MomentumAllocator(top_k=1), max_drawdown=0.3, descriptions={"a": "flip-flop"}))
    assert swarm.reports() == [] and swarm.summary()["reports"] == []
    closes = {"A": [100.0 + day % 3 for day in range(60)], "B": [100.0 + day for day in range(60)]}
    for day in range(1, 60):
        swarm.target_weights(ctx_at(day, closes))
    summary = swarm.summary()
    assert json.loads(json.dumps(summary, allow_nan=False)) == summary
    assert summary["allocator"] == {"label": "momentum", "top_k": 1}
    assert summary["allocate_every_days"] == 7 and summary["max_specialist"] is None
    assert summary["allocations"][0] == {"time": DAY_MS, "allocation": {"a": 0.5, "b": 0.5}}  # warmup
    assert summary["allocations"][-1]["allocation"] == {"a": 0.0, "b": 1.0}
    assert [r["name"] for r in summary["reports"]] == ["a", "b"]
    assert summary["reports"][0]["description"] == "flip-flop"
    assert summary["reports"][1]["days_live"] == 58
    assert summary["overlays"][0]["type"] == "DrawdownBreaker"
    assert "policy" in summary


def test_on_start_resets_everything():
    allocator = Fixed(lambda day: {"a": 1.0})
    swarm = Swarm([Scripted(lambda day: {"A": 1.0}, name="a")], allocator)
    for _ in range(2):
        started(swarm)
        assert swarm.allocation == {} and swarm.history == [] and allocator.calls == []
        assert swarm.specialists[0].last_targets is None and swarm.books[0].equity == 1.0
        for day in range(1, 10):
            swarm.target_weights(ctx_at(day, flat()))
        assert allocator.calls == [1, 8]


def test_name_and_validation():
    one = [Scripted(lambda day: None, name="a")]
    assert Swarm(one, EqualAllocator()).name == "Swarm(equal)"
    assert Swarm(one, MomentumAllocator()).name == "Swarm(momentum)"
    assert Swarm(one, EqualAllocator(), name="mine").name == "mine"
    with pytest.raises(ValueError, match="at least one"):
        Swarm([], EqualAllocator())
    with pytest.raises(ValueError, match="unique"):
        Swarm([Scripted(lambda day: None), Scripted(lambda day: None)], EqualAllocator())
    with pytest.raises(TypeError):
        Swarm([make_agent("buy_and_hold")], EqualAllocator())
    with pytest.raises(TypeError):
        Swarm(one, "equal")
    for bad in (0, -1, math.inf, math.nan, True, "7"):
        with pytest.raises(ValueError):
            Swarm(one, EqualAllocator(), allocate_every_days=bad)
    for bad in (0, -0.1, 1.5):
        with pytest.raises(ValueError):
            Swarm(one, EqualAllocator(), max_specialist=bad)
    with pytest.raises(ValueError, match="unknown specialists"):
        Swarm(one, EqualAllocator(), descriptions={"zz": "?"})
    with pytest.raises(ValueError):
        Swarm(one, EqualAllocator(), min_trade=2)  # WeightStrategy settings are still checked


def test_describe_reads_parameters_off_the_instance():
    assert describe(DualMomentum()) == (
        "Holds the 2 best performers over 30 days at 1/2 each, only if their return is positive"
    )
    assert "1 best performers over 60 days" in describe(DualMomentum(lookback_days=60, top_k=1))
    assert "toward 30% yearly volatility" in describe(VolTargetTrend(target_vol=0.3))
    assert "10-day average is above its 40-day" in describe(SMATrend(fast_days=10, slow_days=40))
    assert "MACD(5, 20) line is above its 4-day signal" in describe(MACDTrend(5, 20, 4))
    assert "over 60 days" in describe(RiskParity(risk_lookback_days=60))
    assert "RSI drops below 30 and holds it until the RSI rises above 70" in describe(
        make_agent("rsi_reversion:entry=30,exit=70")
    )
    assert "(2.5 standard deviations)" in describe(make_agent("bollinger_reversion:n_std=2.5"))
    for key in DEFAULT_SPECIALISTS:
        agent = make_agent(key)
        assert type(agent).__name__ in DESCRIPTIONS
        assert "{" not in describe(agent)
    assert describe(Scripted(lambda day: None)) == "Targets from `script(day)`; None keeps the previous targets."


def test_build_swarm():
    swarm = build_swarm("equal")
    assert [s.name for s in swarm.specialists] == [
        "DualMomentum", "InverseVol", "SMATrend", "RSIReversion",
        "BollingerReversion", "MACDTrend", "RiskParity", "VolTargetTrend",
    ]
    assert swarm.name == "Swarm(equal)" and isinstance(swarm.allocator, EqualAllocator)
    assert swarm.descriptions["DualMomentum"] == describe(swarm.specialists[0])
    custom = build_swarm(
        MomentumAllocator(top_k=1), ["dual_momentum:top_k=1", "sma_trend"],
        allocate_every_days=1, max_specialist=0.5, max_drawdown=0.2,
    )
    assert [s.name for s in custom.specialists] == ["DualMomentum(top_k=1)", "SMATrend"]
    assert custom.allocator.top_k == 1 and custom.allocate_every_days == 1 and custom.max_specialist == 0.5
    assert isinstance(custom.overlays[0], DrawdownBreaker)
    assert isinstance(build_swarm("momentum").allocator, MomentumAllocator)
    with pytest.raises(ValueError, match="valid: equal, momentum"):
        build_swarm("claud")
    with pytest.raises(ValueError, match="unknown agent"):
        build_swarm("equal", ["nope"])
    with pytest.raises(ValueError, match="unique"):
        build_swarm("equal", ["sma_trend", "sma_trend"])


def test_vol_target_specialist_keeps_its_overlay():
    swarm = build_swarm("equal", ["vol_target_trend"])
    assert [type(o) for o in swarm.specialists[0].overlays] == [VolTarget]
    assert swarm.overlays == []
