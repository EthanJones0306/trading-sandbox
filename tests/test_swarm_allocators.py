"""EqualAllocator, MomentumAllocator and the ALLOCATORS registry."""
import pytest

from sandbox.swarm import ALLOCATORS, EqualAllocator, MomentumAllocator, SpecialistReport


def report(name, sharpe=None, return_30d=0.0):
    return SpecialistReport(
        name=name, description="", weights={}, days_live=30.0, return_7d=0.0, return_30d=return_30d,
        return_90d=None, volatility_30d=None, sharpe_30d=sharpe, drawdown=0.0, max_drawdown=0.0, turnover_30d=0.0,
    )


def test_equal_gives_each_specialist_the_same_share():
    reports = [report("a", 2.0), report("b", -1.0), report("c")]
    assert EqualAllocator().allocate(None, reports) == pytest.approx({"a": 1 / 3, "b": 1 / 3, "c": 1 / 3})
    assert EqualAllocator().label == "equal"


def test_momentum_backs_the_top_k_positive_sharpes_in_proportion():
    reports = [report("a", 1.0), report("b", 3.0), report("c", 2.0), report("d", 0.5), report("e", None)]
    assert MomentumAllocator().allocate(None, reports) == pytest.approx({"b": 0.5, "c": 1 / 3, "a": 1 / 6})
    assert MomentumAllocator(top_k=1).allocate(None, reports) == {"b": 1.0}


def test_momentum_skips_non_positive_sharpes():
    reports = [report("a", -1.0), report("b", 0.0), report("c", 2.0), report("d", None)]
    assert MomentumAllocator().allocate(None, reports) == {"c": 1.0}


def test_momentum_goes_to_cash_when_nothing_is_positive():
    reports = [report("a", -1.0), report("b", 0.0), report("c", None)]
    assert MomentumAllocator().allocate(None, reports) == {}


def test_momentum_is_equal_until_there_are_30_days_of_history():
    warmup = [report("a", 5.0, return_30d=None), report("b", -1.0, return_30d=None)]
    assert MomentumAllocator().allocate(None, warmup) == {"a": 0.5, "b": 0.5}
    ready = [report("a", 5.0), report("b", -1.0)]
    assert MomentumAllocator().allocate(None, ready) == {"a": 1.0}


def test_momentum_ties_keep_report_order():
    reports = [report("a", 1.0), report("b", 2.0), report("c", 2.0)]
    assert MomentumAllocator(top_k=1).allocate(None, reports) == {"b": 1.0}


@pytest.mark.parametrize("top_k", [0, -1, 1.5, True, "2"])
def test_momentum_validates_top_k(top_k):
    with pytest.raises(ValueError):
        MomentumAllocator(top_k=top_k)


def test_summaries_and_registry():
    assert EqualAllocator().summary() == {}
    assert MomentumAllocator(top_k=2).summary() == {"top_k": 2}
    assert MomentumAllocator().label == "momentum"
    assert {"equal", "momentum"} <= set(ALLOCATORS)  # others may be registered later
    assert isinstance(ALLOCATORS["momentum"](), MomentumAllocator)
