import pytest

from sandbox.data.intervals import INTERVAL_MS, bars_per_year, interval_ms, parse_date


def test_interval_ms_known_values():
    assert interval_ms("1m") == 60_000
    assert interval_ms("5m") == 300_000
    assert interval_ms("15m") == 900_000
    assert interval_ms("30m") == 1_800_000
    assert interval_ms("1h") == 3_600_000
    assert interval_ms("4h") == 14_400_000
    assert interval_ms("1d") == 86_400_000
    assert set(INTERVAL_MS) == {"1m", "5m", "15m", "30m", "1h", "4h", "1d"}


@pytest.mark.parametrize("bad", ["2h", "1H", "", "1w"])
def test_interval_ms_unknown_raises(bad):
    with pytest.raises(ValueError, match="Unknown interval"):
        interval_ms(bad)


def test_bars_per_year():
    assert bars_per_year("1d") == 365.0
    assert bars_per_year("1h") == 365.0 * 24
    assert bars_per_year("1m") == 365.0 * 24 * 60
    with pytest.raises(ValueError):
        bars_per_year("3d")


def test_parse_date_formats():
    assert parse_date("2024-01-01") == 1_704_067_200_000
    assert parse_date("2024-01-01T01:30") == 1_704_067_200_000 + 90 * 60_000
    assert parse_date("2024-01-01T01:30:15") == 1_704_067_200_000 + 90 * 60_000 + 15_000
    assert parse_date("1970-01-01") == 0


@pytest.mark.parametrize(
    "bad", ["", "2024/01/01", "2024-13-01", "2024-01-01 01:30", "yesterday", "2024-01-01T25:00"]
)
def test_parse_date_invalid_raises(bad):
    with pytest.raises(ValueError, match="Invalid date"):
        parse_date(bad)
