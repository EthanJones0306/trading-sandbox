"""Risk overlays: drawdown breaker, regime filter, risk parity, volatility target and position cap.

Long-only spot: weights are >= 0 and sum to at most 1 (the rest is cash). Every
overlay reads only `ctx`, i.e. bars that have already closed, and is deterministic.
Volatility is estimated from per-bar log returns of closes and annualized with
365 days a year, since crypto trades every day.
"""
from __future__ import annotations

import math
from typing import Mapping, Sequence

from sandbox.portfolio.base import Context, RiskOverlay
from sandbox.portfolio.policy import DAY_MS

# --- Helpers ---------------------------------------------------------------


def log_returns(ctx: Context, symbol: str, n_bars: int) -> list[float] | None:
    """Per-bar log returns over the last `n_bars` bars (from n_bars + 1 closes), oldest first.

    None if there is not enough history.
    """
    if n_bars < 0:
        raise ValueError("n_bars must be >= 0")
    closes = [c.close for c in ctx.market.history(symbol, n_bars + 1)]
    if len(closes) < n_bars + 1:
        return None
    return [math.log(b / a) for a, b in zip(closes, closes[1:])]


def covariance(ctx: Context, symbols: Sequence[str], lookback_days: float) -> list[list[float]] | None:
    """Sample covariance (n-1 denominator) of per-bar log returns over the last `lookback_days`.

    All symbols use the same bars. None if any symbol lacks the history or the
    window holds fewer than 2 returns.
    """
    n_bars = round(lookback_days * ctx.bars_per_day)
    if n_bars < 2:
        return None
    deviations = []
    for symbol in symbols:
        returns = log_returns(ctx, symbol, n_bars)
        if returns is None:
            return None
        mean = sum(returns) / n_bars
        deviations.append([r - mean for r in returns])
    return [[sum(a * b for a, b in zip(di, dj)) / (n_bars - 1) for dj in deviations] for di in deviations]


def annualization(ctx: Context) -> float:
    """Bars per year, the factor that turns per-bar variance into yearly variance: the market's
    measured calendar when known (~252 daily bars for stocks), else 365 days of bars."""
    return ctx.annualization


def portfolio_vol(
    weights: Mapping[str, float], symbols: Sequence[str], cov: Sequence[Sequence[float]], annualization: float
) -> float:
    """Annualized volatility sqrt(w' Σ w * annualization) of `weights` over `symbols` (the order of `cov`)."""
    w = [weights[s] for s in symbols]
    variance = sum(w[i] * cov[i][j] * w[j] for i in range(len(w)) for j in range(len(w)))
    return math.sqrt(max(0.0, variance) * annualization)  # max: rounding can leave a tiny negative


def erc_weights(cov: Sequence[Sequence[float]], max_iter: int = 100_000, tol: float = 1e-10) -> list[float]:
    """Long-only equal-risk-contribution weights (summing to 1) for a covariance with positive variances.

    See `erc_solve`, which also reports whether the solution converged.
    """
    return erc_solve(cov, max_iter, tol)[0]


def erc_solve(
    cov: Sequence[Sequence[float]], max_iter: int = 100_000, tol: float = 1e-10
) -> tuple[list[float], bool]:
    """Equal-risk-contribution weights summing to 1, and whether they converged.

    Two assets have an exact answer: inverse volatility, whatever the correlation.
    Otherwise cyclical coordinate descent on 1/2 x'Σx - (1/n) Σ ln x_i, whose minimum has
    every risk contribution x_i (Σx)_i equal to 1/n; each step solves a quadratic in x_i
    that always has a positive root. Starts from inverse-vol, which is exact for a
    diagonal Σ. Stops when every contribution is within `tol` (relative) of 1/n. Very
    highly correlated assets converge slowly, hence the large iteration cap.
    """
    n = len(cov)
    b = 1 / n
    x = [math.sqrt(b / cov[i][i]) for i in range(n)]
    if n <= 2:
        total = sum(x)
        return [xi / total for xi in x], True
    converged = False
    for _ in range(max_iter):
        for i in range(n):
            c = sum(cov[i][j] * x[j] for j in range(n) if j != i)
            d = math.sqrt(c * c + 4 * cov[i][i] * b)
            # Positive root of cov_ii x^2 + c x - b = 0, in the form that avoids cancellation.
            x[i] = 2 * b / (d + c) if c > 0 else (d - c) / (2 * cov[i][i])
        contributions = [x[i] * sum(cov[i][j] * x[j] for j in range(n)) for i in range(n)]
        if max(abs(rc - b) for rc in contributions) <= tol * b:
            converged = True
            break
    total = sum(x)
    return [xi / total for xi in x], converged


def _check_positive(name: str, value: float) -> None:
    if not (math.isfinite(value) and value > 0):
        raise ValueError(f"{name} must be a finite number > 0, got {value!r}")


# --- Overlays --------------------------------------------------------------


class PositionCap(RiskOverlay):
    """Clip every weight to `max_weight`. The excess stays in cash; it is not redistributed."""

    def __init__(self, max_weight: float):
        if not 0 < max_weight <= 1:
            raise ValueError(f"max_weight must be in (0, 1], got {max_weight!r}")
        self.max_weight = max_weight

    def apply(self, weights: dict[str, float], ctx: Context) -> dict[str, float]:
        capped = [s for s, w in weights.items() if w > self.max_weight]
        if capped:
            from sandbox.portfolio.base import name

            self.note = (f"Position cap: {', '.join(name(s) for s in capped)} held to {self.max_weight:.0%} "
                         "of the portfolio.")
        return {s: min(w, self.max_weight) for s, w in weights.items()}

    def summary(self) -> dict:
        return {"max_weight": self.max_weight}


class VolTarget(RiskOverlay):
    """Scale all weights so the portfolio's estimated yearly volatility hits `target_vol`.

    `target_vol` is an annualized fraction (0.5 = 50% a year). The total is never
    scaled above 1 (no leverage). Weights are left unchanged when there is not enough
    history, no weight, or zero estimated volatility.
    """

    def __init__(self, target_vol: float, lookback_days: float = 30):
        _check_positive("target_vol", target_vol)
        _check_positive("lookback_days", lookback_days)
        self.target_vol = target_vol
        self.lookback_days = lookback_days
        self.reset()

    def reset(self) -> None:
        self.last_vol: float | None = None
        self.last_scale: float | None = None
        self.scaled_down = 0
        self.scaled_up = 0

    def apply(self, weights: dict[str, float], ctx: Context) -> dict[str, float]:
        held = [s for s, w in weights.items() if w > 0]
        if not held:
            return weights
        cov = covariance(ctx, held, self.lookback_days)
        if cov is None:
            return weights
        vol = portfolio_vol(weights, held, cov, annualization(ctx))
        if vol <= 0:
            return weights
        scale = min(self.target_vol / vol, 1 / sum(weights[s] for s in held))
        self.last_vol, self.last_scale = vol, scale
        if abs(scale - 1) > 0.005:
            self.note = (f"Volatility target: the holdings' estimated volatility was {vol:.0%} a year against a "
                         f"{self.target_vol:.0%} target, so exposure was scaled x{scale:.2f}.")
        if scale < 1:
            self.scaled_down += 1
        elif scale > 1:
            self.scaled_up += 1
        return {s: w * scale for s, w in weights.items()}

    def summary(self) -> dict:
        return {
            "target_vol": self.target_vol,
            "lookback_days": self.lookback_days,
            "last_vol": self.last_vol,
            "last_scale": self.last_scale,
            "scaled_down": self.scaled_down,
            "scaled_up": self.scaled_up,
        }


class RiskParity(RiskOverlay):
    """Give every asset with weight > 0 an equal share of portfolio risk, keeping the total.

    Weights are left unchanged when there is not enough history or a selected asset
    has zero variance.
    """

    def __init__(self, lookback_days: float = 30):
        _check_positive("lookback_days", lookback_days)
        self.lookback_days = lookback_days
        self.reset()

    def reset(self) -> None:
        self.applied = 0
        self.not_converged = 0

    def apply(self, weights: dict[str, float], ctx: Context) -> dict[str, float]:
        held = [s for s, w in weights.items() if w > 0]
        if not held:
            return weights
        cov = covariance(ctx, held, self.lookback_days)
        if cov is None or any(cov[i][i] <= 0 for i in range(len(held))):
            return weights
        solved, converged = erc_solve(cov)
        if not converged:  # use the best estimate, but make it visible in the results
            self.not_converged += 1
        total = sum(weights[s] for s in held)
        out = dict(weights)
        for s, w in zip(held, solved):
            out[s] = w * total
        self.applied += 1
        self.note = "Risk parity: weights reshaped so each holding adds an equal share of risk."
        return out

    def summary(self) -> dict:
        return {"lookback_days": self.lookback_days, "applied": self.applied, "not_converged": self.not_converged}


class RegimeFilter(RiskOverlay):
    """Hold cash while the anchor (the first symbol, e.g. BTCUSDT or SPY) closes below its
    `trend_days` daily average; otherwise leave the weights alone.

    Uses `apply`, so it acts when the strategy sets new targets. Weights are unchanged until
    the anchor has `trend_days` days of history.
    """

    def __init__(self, trend_days: int = 200):
        if isinstance(trend_days, bool) or not (isinstance(trend_days, int) and trend_days >= 2):
            raise ValueError(f"regime_days must be an integer >= 2, got {trend_days!r}")
        self.trend_days = trend_days
        self.reset()

    def reset(self) -> None:
        self.off_decisions = 0
        self.on_decisions = 0

    def apply(self, weights: dict[str, float], ctx: Context) -> dict[str, float]:
        from sandbox.agents.indicators import recent_daily_closes, sma  # agents import this module

        anchor = ctx.market.symbols[0]
        closes = recent_daily_closes(ctx.market, anchor, ctx.bars_per_day, self.trend_days)
        average = sma(closes, self.trend_days)
        if average is None:
            return weights
        if closes[-1] < average:
            self.off_decisions += 1
            if any(weights.values()):
                self.note = (f"Regime filter: {anchor.removesuffix('USDT')} closed at {closes[-1]:,.6g}, below its "
                             f"{self.trend_days}-day average of {average:,.6g}, so the portfolio holds cash.")
            return {s: 0.0 for s in weights}
        self.on_decisions += 1
        return weights

    def summary(self) -> dict:
        return {"trend_days": self.trend_days, "risk_off_decisions": self.off_decisions,
                "risk_on_decisions": self.on_decisions}


class DrawdownBreaker(RiskOverlay):
    """Go to cash when equity falls `max_drawdown` below its peak; re-engage after `cooldown_days`.

    Acts only through `force`, which runs on every bar. While tripped it returns
    all-zero weights. Once the cooldown has passed (by bar time) it returns None again
    and restarts the peak from the current equity, so it does not trip again at once.
    """

    def __init__(self, max_drawdown: float = 0.15, cooldown_days: float = 7):
        if not 0 < max_drawdown < 1:
            raise ValueError(f"max_drawdown must be in (0, 1), got {max_drawdown!r}")
        if not (math.isfinite(cooldown_days) and cooldown_days >= 0):
            raise ValueError(f"cooldown_days must be a finite number >= 0, got {cooldown_days!r}")
        self.max_drawdown = max_drawdown
        self.cooldown_days = cooldown_days
        self.reset()

    def reset(self) -> None:
        self.peak: float | None = None
        self.tripped_at: int | None = None
        self.trip_times: list[int] = []

    def force(self, ctx: Context) -> Mapping[str, float] | None:
        equity = ctx.portfolio.equity
        now = ctx.market.time
        cash = {s: 0.0 for s in ctx.market.symbols}
        if self.tripped_at is not None:
            if now - self.tripped_at < self.cooldown_days * DAY_MS:
                return cash
            self.tripped_at = None
            self.peak = equity
            return None
        self.peak = equity if self.peak is None else max(self.peak, equity)
        if equity <= self.peak * (1 - self.max_drawdown):
            self.tripped_at = now
            self.trip_times.append(now)
            self.note = (f"Drawdown breaker: equity fell {1 - equity / self.peak:.0%} from its peak "
                         f"(limit {self.max_drawdown:.0%}), so the portfolio goes to cash for {self.cooldown_days:g} days")
            return cash
        return None

    def summary(self) -> dict:
        return {
            "max_drawdown": self.max_drawdown,
            "cooldown_days": self.cooldown_days,
            "trips": len(self.trip_times),
            "trip_times": list(self.trip_times),
        }
