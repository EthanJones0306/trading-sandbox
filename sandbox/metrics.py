"""Performance metrics for a backtest: returns, risk ratios, drawdowns and trade stats.

Per-bar returns are simple returns between consecutive equity points. Volatility,
Sharpe and Sortino are annualized by sqrt(bars_per_year) with a risk-free rate of 0.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from statistics import fmean, stdev
from typing import Mapping, Sequence

from sandbox.types import Fill, FillKind

CLOSING_KINDS = frozenset(
    {FillKind.SPOT_SELL, FillKind.CLOSE_LONG, FillKind.CLOSE_SHORT, FillKind.LIQUIDATION}
)
# Return dispersion below this is floating-point noise (e.g. a perfectly steady
# curve) and is treated as zero, so ratios are None rather than astronomically large.
_ZERO_DISPERSION = 1e-12


@dataclass(frozen=True)
class Metrics:
    total_return: float  # fraction: 0.10 = +10%
    cagr: float | None  # fraction per year; None if the curve spans < 1 bar
    volatility: float | None  # annualized sample stdev of per-bar returns; None if < 2 returns
    sharpe: float | None  # None if < 2 returns or zero stdev
    sortino: float | None  # None if < 2 returns or no downside
    max_drawdown: float  # positive fraction: 0.25 = 25% peak-to-trough
    calmar: float | None  # cagr / max_drawdown; None if either is unavailable or dd is 0
    n_trades: int  # number of fills
    n_round_trips: int  # number of closing fills
    win_rate: float | None  # share of round trips with positive P&L after entry AND exit fees
    total_fees: float
    final_equity: float
    exposure: float | None  # share of bars in the market; None if not provided

    def to_dict(self) -> dict[str, float | int | None]:
        """JSON-friendly dict; non-finite floats (e.g. an overflowing CAGR) become None."""
        return {
            key: None if isinstance(value, float) and not math.isfinite(value) else value
            for key, value in asdict(self).items()
        }


def drawdown_series(values: Sequence[float]) -> list[float]:
    """Drawdown at each point as a positive fraction of the running peak.

    The first value must be positive, so the running peak always is.
    """
    if values and values[0] <= 0:
        raise ValueError(f"values must start positive, got {values[0]}")
    peak = -math.inf
    series = []
    for value in values:
        peak = max(peak, value)
        series.append((peak - value) / peak)
    return series


def max_drawdown(values: Sequence[float]) -> float:
    """Largest peak-to-trough decline as a positive fraction (0.0 for no decline)."""
    return max(drawdown_series(values), default=0.0)


def compute_metrics(
    equity_curve: Sequence[tuple[int, float]],
    fills: Sequence[Fill],
    bars_per_year: float,
    in_market: Sequence[bool] | None = None,
) -> Metrics:
    """Summarize a run. `equity_curve` is (time_ms, equity) per bar, oldest first,
    starting with the starting equity; `in_market[i]` says whether bar i held exposure.
    """
    if not equity_curve:
        raise ValueError("equity_curve is empty")
    if bars_per_year <= 0:
        raise ValueError(f"bars_per_year must be > 0, got {bars_per_year}")
    times = [t for t, _ in equity_curve]
    if any(later <= earlier for earlier, later in zip(times, times[1:])):
        raise ValueError("equity_curve times must be strictly increasing")
    if in_market is not None and len(in_market) != len(equity_curve):
        raise ValueError(
            f"in_market has {len(in_market)} entries but equity_curve has {len(equity_curve)}"
        )
    equity = [e for _, e in equity_curve]
    start, final = equity[0], equity[-1]
    if start <= 0:
        raise ValueError(f"starting equity must be > 0, got {start}")

    # A bar starting from zero equity has no defined return; skip such bars.
    returns = [cur / prev - 1.0 for prev, cur in zip(equity, equity[1:]) if prev > 0]
    annualizer = math.sqrt(bars_per_year)
    volatility = sharpe = sortino = None
    if len(returns) >= 2:
        mean_return = fmean(returns)
        sd = stdev(returns)
        volatility = sd * annualizer
        if sd > _ZERO_DISPERSION:
            sharpe = mean_return / sd * annualizer
        downside = math.sqrt(fmean([min(r, 0.0) ** 2 for r in returns]))
        if downside > _ZERO_DISPERSION:
            sortino = mean_return / downside * annualizer

    cagr = _cagr(start, final, years=(len(equity) - 1) / bars_per_year)
    dd = max_drawdown(equity)
    closing = [f for f in fills if f.kind in CLOSING_KINDS]
    wins = sum(1 for net in round_trip_net_pnl(fills) if net > 0)

    return Metrics(
        total_return=final / start - 1.0,
        cagr=cagr,
        volatility=volatility,
        sharpe=sharpe,
        sortino=sortino,
        max_drawdown=dd,
        calmar=cagr / dd if cagr is not None and dd > 0 else None,
        n_trades=len(fills),
        n_round_trips=len(closing),
        win_rate=wins / len(closing) if closing else None,
        total_fees=sum(f.fee for f in fills),
        final_equity=final,
        exposure=sum(map(bool, in_market)) / len(in_market) if in_market is not None else None,
    )


def round_trip_net_pnl(fills: Sequence[Fill]) -> list[float]:
    """Net P&L of every closing fill, after its exit fee and its share of entry fees.

    Spot entry fees are pooled per symbol and released pro rata to the quantity sold.
    A leveraged position's opening fee is matched by position_id.
    """
    spot_qty: dict[str, float] = {}
    spot_fees: dict[str, float] = {}
    open_fees: dict[int, float] = {}
    nets = []
    for f in fills:
        if f.kind == FillKind.SPOT_BUY:
            spot_qty[f.symbol] = spot_qty.get(f.symbol, 0.0) + f.quantity
            spot_fees[f.symbol] = spot_fees.get(f.symbol, 0.0) + f.fee
        elif f.kind in (FillKind.OPEN_LONG, FillKind.OPEN_SHORT):
            open_fees[f.position_id] = f.fee
        elif f.kind == FillKind.SPOT_SELL:
            held = spot_qty.get(f.symbol, 0.0)
            share = min(1.0, f.quantity / held) if held > 0 else 1.0
            entry_fee = spot_fees.get(f.symbol, 0.0) * share
            spot_qty[f.symbol] = max(0.0, held - f.quantity) if share < 1.0 else 0.0
            spot_fees[f.symbol] = spot_fees.get(f.symbol, 0.0) - entry_fee
            nets.append(f.realized_pnl - f.fee - entry_fee)
        elif f.kind in CLOSING_KINDS:
            nets.append(f.realized_pnl - f.fee - open_fees.pop(f.position_id, 0.0))
    return nets


def _cagr(start: float, final: float, years: float) -> float | None:
    """Compound annual growth rate; -1.0 if wiped out, inf if it overflows a float."""
    if years <= 0:
        return None
    if final <= 0:
        return -1.0
    try:
        return (final / start) ** (1.0 / years) - 1.0
    except OverflowError:
        return math.inf


def benchmark_curve(
    closes_by_symbol: Mapping[str, Sequence[float]],
    times: Sequence[int],
    starting_equity: float,
) -> list[tuple[int, float]]:
    """Cost-free equal-weight buy-and-hold, invested at the first close:
    equity_i = starting_equity * mean over symbols of (close_i / close_0).
    """
    if not closes_by_symbol:
        raise ValueError("closes_by_symbol is empty")
    if not times:
        raise ValueError("times is empty")
    if starting_equity <= 0:
        raise ValueError(f"starting_equity must be > 0, got {starting_equity}")
    for symbol, closes in closes_by_symbol.items():
        if len(closes) != len(times):
            raise ValueError(f"{symbol} has {len(closes)} closes but there are {len(times)} times")
        if closes[0] <= 0:
            raise ValueError(f"{symbol} first close must be > 0, got {closes[0]}")
    series = list(closes_by_symbol.values())
    return [
        (t, starting_equity * fmean([closes[i] / closes[0] for closes in series]))
        for i, t in enumerate(times)
    ]
