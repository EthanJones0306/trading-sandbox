"""ShadowBook and SpecialistReport: shadow record maths worked out by hand."""
import json
import math

import pytest

from sandbox.portfolio.policy import DAY_MS
from sandbox.swarm import ShadowBook

HOUR_MS = 3_600_000


def book(cost_rate=0.0):
    return ShadowBook("S", "a test specialist", cost_rate)


def test_returns_use_previous_weights_and_costs_are_charged_on_changes():
    b = book(cost_rate=0.01)
    b.update(0, {"A": 100.0, "B": 50.0}, {"A": 0.5, "B": 0.0})
    assert b.equity == pytest.approx(1 - 0.01 * 0.5)  # bought half the book
    b.update(DAY_MS, {"A": 110.0, "B": 40.0}, None)  # +10% on A at 0.5; B unheld; no trade
    assert b.equity == pytest.approx(0.995 * 1.05)
    assert b.weights == {"A": 0.5, "B": 0.0}
    b.update(2 * DAY_MS, {"A": 99.0, "B": 40.0}, {"A": 0.0, "B": 0.5})  # -10% on A, then switch A -> B
    assert b.equity == pytest.approx(0.995 * 1.05 * 0.95 * (1 - 0.01 * 1.0))
    b.update(3 * DAY_MS, {"A": 50.0, "B": 44.0}, None)  # A's crash no longer matters; B +10% at 0.5
    assert b.equity == pytest.approx(0.995 * 1.05 * 0.95 * 0.99 * 1.05)

    report = b.report(3 * DAY_MS)
    assert report.weights == {"A": 0.0, "B": 0.5}
    assert report.turnover_30d == pytest.approx(1.5)  # 0.5 to enter, then 1.0 (sell 0.5, buy 0.5)
    peak = 0.995 * 1.05
    assert report.drawdown == pytest.approx(1 - b.equity / peak)
    assert report.max_drawdown == pytest.approx(1 - 0.995 * 1.05 * 0.95 * 0.99 / peak)
    assert report.days_live == 3.0


def test_starts_in_cash_and_the_first_update_earns_nothing():
    b = book()
    b.update(0, {"A": 100.0}, None)
    b.update(DAY_MS, {"A": 200.0}, {"A": 1.0})  # cash until now, so the doubling is missed
    b.update(2 * DAY_MS, {"A": 220.0}, None)
    assert b.equity == pytest.approx(1.1)


def test_horizons_come_from_timestamps():
    b = book()
    prices = [100.0 * 1.01**day for day in range(100)]
    for day, price in enumerate(prices):
        b.update(day * DAY_MS, {"A": price}, {"A": 1.0})
        report = b.report(day * DAY_MS)
        assert report.days_live == day
        for days, value in ((7, report.return_7d), (30, report.return_30d), (90, report.return_90d)):
            if day < days:
                assert value is None
            else:
                assert value == pytest.approx(1.01**days - 1)


def test_horizon_uses_the_latest_update_at_or_before_the_cutoff():
    b = book()
    b.update(0, {"A": 100.0}, {"A": 1.0})
    b.update(3 * DAY_MS, {"A": 110.0}, None)
    b.update(10 * DAY_MS, {"A": 121.0}, None)
    assert b.report(10 * DAY_MS).return_7d == pytest.approx(0.1)  # from day 3, the update at the cutoff
    b.update(10 * DAY_MS + HOUR_MS, {"A": 121.0}, None)
    assert b.report(10 * DAY_MS + HOUR_MS).return_7d == pytest.approx(0.1)  # still day 3
    assert b.report(11 * DAY_MS).return_7d == pytest.approx(0.1)  # reporting later than the last update

    late = book()
    late.update(3 * DAY_MS, {"A": 100.0}, {"A": 1.0})
    late.update(9 * DAY_MS, {"A": 110.0}, None)
    assert late.report(9 * DAY_MS + 23 * HOUR_MS).return_7d is None  # history starts after the cutoff
    assert late.report(10 * DAY_MS).return_7d == pytest.approx(0.1)


def test_volatility_and_sharpe_by_hand():
    b = book()
    for day, price in enumerate([100.0, 101.0, 101.0 * 1.03]):
        b.update(day * DAY_MS, {"A": price}, {"A": 1.0})
    report = b.report(2 * DAY_MS)
    sd = math.sqrt(((0.01 - 0.02) ** 2 + (0.03 - 0.02) ** 2) / 1)  # sample stdev of [0.01, 0.03]
    assert report.volatility_30d == pytest.approx(sd * math.sqrt(365))
    assert report.sharpe_30d == pytest.approx(0.02 / sd * math.sqrt(365))


def test_annualization_follows_the_update_spacing():
    b = book()
    for hour, price in enumerate([100.0, 101.0, 101.0 * 1.03]):
        b.update(hour * HOUR_MS, {"A": price}, {"A": 1.0})
    sd = math.sqrt(2) * 0.01
    assert b.report(2 * HOUR_MS).volatility_30d == pytest.approx(sd * math.sqrt(365 * 24))


def test_sharpe_and_volatility_need_two_returns_and_some_movement():
    b = book()
    b.update(0, {"A": 100.0}, {"A": 1.0})
    report = b.report(0)
    assert (report.volatility_30d, report.sharpe_30d) == (None, None)
    b.update(DAY_MS, {"A": 110.0}, None)
    report = b.report(DAY_MS)  # one return
    assert (report.volatility_30d, report.sharpe_30d) == (None, None)
    b.update(2 * DAY_MS, {"A": 121.0}, None)  # two equal returns: stdev 0
    report = b.report(2 * DAY_MS)
    assert report.volatility_30d == 0.0 and report.sharpe_30d is None

    cash = book()
    for day in range(5):
        cash.update(day * DAY_MS, {"A": 100.0 + day}, None)
    report = cash.report(4 * DAY_MS)
    assert report.volatility_30d == 0.0 and report.sharpe_30d is None
    assert report.return_7d is None and report.drawdown == 0.0 and report.turnover_30d == 0.0


def test_thirty_day_window_drops_older_returns_and_turnover():
    b = book(cost_rate=0.001)
    b.update(0, {"A": 100.0}, {"A": 1.0})
    b.update(DAY_MS, {"A": 200.0}, {"A": 0.5})  # a huge return and a trade, 40 days before the report
    price = 200.0
    for day in range(2, 42):
        price *= 1.01 if day % 2 else 0.99
        b.update(day * DAY_MS, {"A": price}, None)
    report = b.report(41 * DAY_MS)
    assert report.turnover_30d == 0.0
    returns = [0.5 * (0.01 if day % 2 else -0.01) for day in range(12, 42)]  # the 30 returns in the window
    mean = sum(returns) / 30
    sd = math.sqrt(sum((r - mean) ** 2 for r in returns) / 29)
    assert report.volatility_30d == pytest.approx(sd * math.sqrt(365))
    assert report.sharpe_30d == pytest.approx(mean / sd * math.sqrt(365))


def test_report_before_any_update():
    report = book().report(0)
    assert report.days_live == 0.0 and report.weights == {}
    assert report.return_7d is None and report.sharpe_30d is None
    assert report.drawdown == report.max_drawdown == report.turnover_30d == 0.0


def test_to_dict_is_strict_json():
    b = book(cost_rate=0.002)
    for day in range(40):
        b.update(day * DAY_MS, {"A": 100.0 + day % 3}, {"A": 0.3 * (day % 2)})
    data = b.report(39 * DAY_MS).to_dict()
    assert json.loads(json.dumps(data, allow_nan=False)) == data
    assert data["name"] == "S" and data["description"] == "a test specialist"
    assert data["weights"] == {"A": 0.3}


def test_validation():
    with pytest.raises(ValueError):
        ShadowBook("S", "", -0.1)
    with pytest.raises(ValueError):
        ShadowBook("S", "", 0.5)
    with pytest.raises(ValueError):
        ShadowBook("S", "", math.nan)
    b = book()
    b.update(DAY_MS, {"A": 1.0}, None)
    with pytest.raises(ValueError, match="increase"):
        b.update(DAY_MS, {"A": 1.0}, None)
    with pytest.raises(ValueError, match="before the last update"):
        b.report(0)
