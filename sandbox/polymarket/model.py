"""Probabilities for crypto price markets from volatility alone (no view on direction).

The price is modelled as a random walk in log terms (geometric Brownian motion) with zero
expected return and volatility sigma measured from recent Binance prices, the textbook
options-pricing assumption:
  above  P(price at time T > K) = N(d), d = (ln(S/K) - sigma^2 t / 2) / (sigma sqrt t)
  hit    P(price touches K at any time before T): the reflection principle for a drifting
         Brownian motion (the chance the running maximum, or minimum, crosses the barrier).
`vol_mult` scales sigma: crypto has fatter tails than a normal distribution, and the backtest
measures which multiple is best calibrated.
"""
from __future__ import annotations

import math
from statistics import fmean, stdev
from typing import Sequence

YEAR_MS = 365 * 86_400_000


def norm_cdf(x: float) -> float:
    return 0.5 * math.erfc(-x / math.sqrt(2))


def prob_above(spot: float, strike: float, sigma: float, t_years: float) -> float:
    """P(S_T > K) for a driftless (martingale) price with yearly volatility `sigma`."""
    if t_years <= 0 or sigma <= 0:
        return 1.0 if spot > strike else 0.0
    s = sigma * math.sqrt(t_years)
    return norm_cdf((math.log(spot / strike) - s * s / 2) / s)


def prob_touch(spot: float, barrier: float, sigma: float, t_years: float) -> float:
    """P(the price touches `barrier` at some time within `t_years`): above or below the spot."""
    if barrier == spot:
        return 1.0  # already there
    if t_years <= 0 or sigma <= 0:
        return 0.0
    b = math.log(barrier / spot)        # distance in log price: > 0 up, < 0 down
    mu = -sigma * sigma / 2             # log drift of a martingale price
    s = sigma * math.sqrt(t_years)
    if b > 0:  # P(max >= b)
        p = norm_cdf((-b + mu * t_years) / s) + math.exp(2 * mu * b / sigma ** 2) * norm_cdf((-b - mu * t_years) / s)
    else:      # P(min <= b)
        p = norm_cdf((b - mu * t_years) / s) + math.exp(2 * mu * b / sigma ** 2) * norm_cdf((b + mu * t_years) / s)
    return min(1.0, max(0.0, p))


def realized_vol(closes: Sequence[float], bars_per_year: float) -> float | None:
    """Yearly volatility from the sample stdev of log returns between consecutive closes."""
    if len(closes) < 3:
        return None
    rets = [math.log(b / a) for a, b in zip(closes, closes[1:]) if a > 0 and b > 0]
    if len(rets) < 2:
        return None
    return stdev(rets) * math.sqrt(bars_per_year)


def market_probability(kind: str, direction: str, spot: float, strike: float, sigma: float, t_ms: int,
                       touched: bool = False) -> float:
    """The model's YES probability for a parsed market, `t_ms` before it resolves.

    `touched`: for hit markets, whether the window's high (or low) already reached the strike.
    """
    t = max(0.0, t_ms / YEAR_MS)
    if kind == "above":
        return prob_above(spot, strike, sigma, t)
    if touched:
        return 1.0
    if direction == "up" and spot >= strike or direction == "down" and spot <= strike:
        return 1.0
    return prob_touch(spot, strike, sigma, t)


def brier(probs: Sequence[float], outcomes: Sequence[int]) -> float | None:
    """Mean squared error of probabilities against 0/1 outcomes (0 = perfect, 0.25 = always 50%)."""
    pairs = list(zip(probs, outcomes))
    return fmean((p - o) ** 2 for p, o in pairs) if pairs else None


def log_loss(probs: Sequence[float], outcomes: Sequence[int], eps: float = 1e-4) -> float | None:
    pairs = list(zip(probs, outcomes))
    if not pairs:
        return None
    def clip(p: float) -> float:
        return min(1 - eps, max(eps, p))

    return fmean(-math.log(clip(p)) if o else -math.log(1 - clip(p)) for p, o in pairs)
