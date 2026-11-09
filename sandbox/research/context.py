"""The market researcher: a shared, plain-math read of the whole market at one bar.

Every strategy and LLM agent can ask for the same `MarketContext`, computed from closed
bars only (no look-ahead), with no API calls, so it is free, instant and repeatable.

The first symbol is the *anchor*: BTCUSDT for crypto, SPY for stocks. The context says:
  * the anchor's trend: its close against its `trend_days` average, 30-day return and volatility
  * breadth: the share of all assets above their 50- and 200-day averages
  * rotation: the share of the other assets that beat the anchor over `season_days`
    (crypto's "altcoin season" measure), and their average strength against it over 30 days
  * a regime label from those:
      risk_off    the anchor is below its long average
      anchor_led  the anchor is in an uptrend and leads (e.g. a Bitcoin season)
      broad       the anchor is in an uptrend and at least half the others beat it (an altcoin season)
      unknown     not enough history yet
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from statistics import fmean, stdev
from typing import Callable, Sequence

from sandbox.types import MarketSnapshot


def recent_daily_closes(market, symbol, bars_per_day, n_days):
    # Imported on use: sandbox.agents imports this module, so importing it at the top would loop.
    from sandbox.agents.indicators import recent_daily_closes as closes

    return closes(market, symbol, bars_per_day, n_days)


def sma(values, n):
    from sandbox.agents.indicators import sma as average

    return average(values, n)

REGIMES = ("risk_off", "anchor_led", "broad", "unknown")


@dataclass(frozen=True)
class MarketContext:
    time: int
    anchor: str
    n_assets: int  # assets with enough history to be counted (anchor included)
    anchor_trend: float | None  # anchor close / its trend_days average - 1
    anchor_return_30d: float | None
    anchor_vol_30d: float | None  # annualized, from daily log returns
    breadth_50d: float | None  # share of assets above their 50-day average
    breadth_200d: float | None
    others_beating_anchor: float | None  # share of non-anchor assets that beat it over season_days
    others_vs_anchor_30d: float | None  # mean 30-day log return of the others relative to the anchor
    regime: str
    trend_days: int
    season_days: int

    def to_dict(self) -> dict:
        return asdict(self)

    def brief(self, name: Callable[[str], str] = str) -> str:
        """A short plain-English market briefing (for LLM prompts and reports).

        `name` maps a symbol to how it should appear, e.g. an anonymized alias.
        """
        def pct(x: float | None) -> str:
            return "n/a" if x is None else f"{x * 100:+.1f}%"

        def share(x: float | None) -> str:
            return "n/a" if x is None else f"{x * 100:.0f}%"

        anchor = name(self.anchor)
        lines = [
            f"Regime: {self.regime} ({_REGIME_TEXT[self.regime]})",
            f"Anchor asset {anchor}: {pct(self.anchor_trend)} vs its {self.trend_days}-day average, "
            f"{pct(self.anchor_return_30d)} over 30 days, volatility {share(self.anchor_vol_30d)} a year",
            f"Breadth: {share(self.breadth_50d)} of {self.n_assets} assets above their 50-day average, "
            f"{share(self.breadth_200d)} above their 200-day average",
            f"Rotation: {share(self.others_beating_anchor)} of the other assets beat {anchor} over "
            f"{self.season_days} days; on average they did {pct(self.others_vs_anchor_30d)} against it over 30 days",
        ]
        return "\n".join(lines)


_REGIME_TEXT = {
    "risk_off": "the anchor is below its long-term average",
    "anchor_led": "the anchor is in an uptrend and is leading the other assets",
    "broad": "the anchor is in an uptrend and most other assets are beating it",
    "unknown": "not enough history yet",
}


def research(
    market: MarketSnapshot,
    bars_per_day: float,
    *,
    days_per_year: float = 365.0,
    trend_days: int = 200,
    season_days: int = 90,
    symbols: Sequence[str] | None = None,
) -> MarketContext:
    """The market context after the latest closed bar. `symbols` defaults to every symbol
    trading now; the anchor is always `market.symbols[0]`."""
    anchor = market.symbols[0]
    universe = [anchor, *[s for s in (symbols or market.symbols) if s != anchor]]
    longest = max(trend_days, season_days, 200) + 1
    closes = {s: recent_daily_closes(market, s, bars_per_day, longest) for s in universe}

    a = closes[anchor]
    a_long = sma(a, trend_days)
    anchor_trend = a[-1] / a_long - 1 if a_long else None
    anchor_return_30d = _ret(a, 30)
    anchor_vol = _vol(a, 30)
    anchor_vol_30d = anchor_vol * math.sqrt(days_per_year) if anchor_vol is not None else None

    breadth_50d = _share([c[-1] > m for c in closes.values() if (m := sma(c, 50))])
    breadth_200d = _share([c[-1] > m for c in closes.values() if (m := sma(c, 200))])

    a_season = _ret(a, season_days)
    a_30 = _ret(a, 30)
    beating, relative = [], []
    for s in universe[1:]:
        c = closes[s]
        r = _ret(c, season_days)
        if r is not None and a_season is not None:
            beating.append(r > a_season)
        r30 = _ret(c, 30)
        if r30 is not None and a_30 is not None:
            relative.append(math.log((1 + r30) / (1 + a_30)))
    others_beating = _share(beating)
    others_vs_anchor = math.exp(fmean(relative)) - 1 if relative else None

    if anchor_trend is None:
        regime = "unknown"
    elif anchor_trend < 0:
        regime = "risk_off"
    elif others_beating is not None and others_beating >= 0.5:
        regime = "broad"
    else:
        regime = "anchor_led"
    counted = sum(1 for c in closes.values() if len(c) >= 31)
    return MarketContext(
        time=market.time, anchor=anchor, n_assets=counted, anchor_trend=anchor_trend,
        anchor_return_30d=anchor_return_30d, anchor_vol_30d=anchor_vol_30d, breadth_50d=breadth_50d,
        breadth_200d=breadth_200d, others_beating_anchor=others_beating, others_vs_anchor_30d=others_vs_anchor,
        regime=regime, trend_days=trend_days, season_days=season_days,
    )


def relative_return(market: MarketSnapshot, symbol: str, bars_per_day: float, days: int) -> float | None:
    """`symbol`'s return over `days` days measured in the anchor (e.g. an altcoin priced in BTC)."""
    anchor = market.symbols[0]
    s = recent_daily_closes(market, symbol, bars_per_day, days + 1)
    a = recent_daily_closes(market, anchor, bars_per_day, days + 1)
    rs, ra = _ret(s, days), _ret(a, days)
    return None if rs is None or ra is None else (1 + rs) / (1 + ra) - 1


def liquid_symbols(market: MarketSnapshot, bars_per_day: float, n: int, days: int = 30) -> list[str]:
    """The `n` symbols trading now with the most dollar volume (volume x close) over `days` days,
    most liquid first; the anchor is always included and first. A measure of "the top coins at
    the time" that uses only past bars, so the universe is not chosen with hindsight."""
    anchor = market.symbols[0]
    bars = max(1, round(days * bars_per_day))
    volume = {s: sum(c.volume * c.close for c in market.history(s, bars)) for s in market.symbols[1:]}
    ranked = sorted(volume, key=lambda s: (-volume[s], market.symbols.index(s)))
    return [anchor, *ranked[:max(0, n - 1)]]


def _ret(closes: Sequence[float], days: int) -> float | None:
    return closes[-1] / closes[-1 - days] - 1 if len(closes) >= days + 1 else None


def _vol(closes: Sequence[float], days: int) -> float | None:
    if len(closes) < days + 1:
        return None
    window = closes[-days - 1:]
    return stdev(math.log(b / a) for a, b in zip(window, window[1:]))


def _share(flags: Sequence[bool]) -> float | None:
    return sum(flags) / len(flags) if flags else None
