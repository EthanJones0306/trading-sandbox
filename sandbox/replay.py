"""Replay runner: steps every agent through the same price history.

Per bar i, for each agent:
  1. Fill the orders it placed after bar i-1, at bar i's open.
  2. Liquidate leveraged positions that bar i's high/low crossed.
  3. Mark equity at bar i's close.
  4. Show the agent bars 0..i only and collect its orders for bar i+1.

Agents trade against the same prices independently: their orders do not move
the market. Orders placed after the final bar are dropped (there is no next open).
"""
from __future__ import annotations

import math
import traceback
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Mapping, Sequence

from .engine import Account, Broker
from .metrics import Metrics, benchmark_curve, compute_metrics
from .types import (
    Agent,
    Candle,
    ClosePosition,
    CostModel,
    Fill,
    MarketOrder,
    OpenPosition,
    Order,
    Rejection,
)


class ReplaySnapshot:
    """What an agent sees after bar `index` closes. Implements types.MarketSnapshot.

    The runner builds it over each agent's own record of bars that have already
    closed, so no future bar is reachable through it.
    """

    __slots__ = ("_candles", "_index", "symbols", "time")

    def __init__(self, candles: Mapping[str, Sequence[Candle]], symbols: tuple[str, ...], index: int):
        self._candles = candles
        self._index = index
        self.symbols = symbols
        self.time = candles[symbols[0]][index].open_time

    def _series(self, symbol: str) -> Sequence[Candle]:
        try:
            return self._candles[symbol]
        except KeyError:
            raise KeyError(f"Unknown symbol {symbol!r}; available: {', '.join(self.symbols)}") from None

    def price(self, symbol: str) -> float:
        return self._series(symbol)[self._index].close

    def history(self, symbol: str, lookback: int | None = None) -> Sequence[Candle]:
        series = self._series(symbol)
        end = self._index + 1
        if lookback is None:
            return tuple(series[:end])
        if lookback < 0:
            raise ValueError("lookback must be >= 0")
        return tuple(series[max(0, end - lookback):end])


@dataclass
class AgentResult:
    name: str
    metrics: Metrics
    equity_curve: list[tuple[int, float]]
    fills: list[Fill]
    rejections: list[Rejection]
    errors: list[str] = field(default_factory=list)
    extra: dict = field(default_factory=dict)  # from Agent.summary()


@dataclass
class BacktestResult:
    symbols: tuple[str, ...]
    start_time: int
    end_time: int
    n_bars: int
    starting_cash: float
    cost: CostModel
    benchmark: Metrics
    agents: list[AgentResult]
    benchmark_curve: list[tuple[int, float]] = field(default_factory=list)

    def leaderboard(self) -> list[AgentResult]:
        """Agents ranked by final equity, best first."""
        return sorted(self.agents, key=lambda r: r.metrics.final_equity, reverse=True)

    def to_dict(self) -> dict[str, Any]:
        return _jsonable({
            "symbols": self.symbols,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "n_bars": self.n_bars,
            "starting_cash": self.starting_cash,
            "cost": asdict(self.cost),
            "benchmark": self.benchmark.to_dict(),
            "benchmark_curve": self.benchmark_curve,
            "agents": [
                {
                    "name": r.name,
                    "metrics": r.metrics.to_dict(),
                    "equity_curve": r.equity_curve,
                    "fills": [asdict(f) for f in r.fills],
                    "rejections": [
                        {"time": x.time, "reason": x.reason, "order": {"type": type(x.order).__name__, **asdict(x.order)}}
                        for x in r.rejections
                    ],
                    "errors": r.errors,
                    "extra": r.extra,
                }
                for r in self.leaderboard()
            ],
        })


def run_backtest(
    candles: Mapping[str, Sequence[Candle]],
    agents: Sequence[Agent],
    *,
    bars_per_year: float,
    starting_cash: float = 10_000.0,
    cost: CostModel = CostModel(),
) -> BacktestResult:
    """Replay `candles` for every agent and score them.

    `candles` maps symbol -> bars, all with identical open_time sequences
    (use sandbox.data.load_aligned). Each agent gets its own account.
    An exception inside an agent is recorded in its result and treated as
    "no orders" for that bar, so one broken agent cannot stop the run.
    """
    symbols = _validate(candles, agents)
    # Immutable copy: nothing an agent does can change the prices orders fill at.
    candles = {s: tuple(candles[s]) for s in symbols}
    times = [c.open_time for c in candles[symbols[0]]]
    n = len(times)
    broker = Broker(cost)

    accounts = [Account(a.name, starting_cash) for a in agents]
    # Each agent's own record of closed bars; its snapshots read only from this.
    seen: list[dict[str, list[Candle]]] = [{s: [] for s in symbols} for _ in agents]
    curves: list[list[tuple[int, float]]] = [[] for _ in agents]
    in_market: list[list[bool]] = [[] for _ in agents]
    errors: list[list[str]] = [[] for _ in agents]
    pending: list[list[Order]] = [[] for _ in agents]

    for k, agent in enumerate(agents):
        _call(agent.on_start, errors[k], "on_start", symbols)

    for i in range(n):
        bars = {s: candles[s][i] for s in symbols}
        closes = {s: bars[s].close for s in symbols}

        for k, agent in enumerate(agents):
            account = accounts[k]
            for order in pending[k]:
                result = _execute(broker, account, order, bars, times[i])
                if isinstance(result, Fill):
                    _call(agent.on_fill, errors[k], "on_fill", result)
                else:
                    _call(agent.on_reject, errors[k], "on_reject", result)
            pending[k] = []

            for fill in broker.check_liquidations(account, bars, times[i]):
                _call(agent.on_fill, errors[k], "on_fill", fill)

            curves[k].append((times[i], account.equity(closes)))
            in_market[k].append(bool(account.holdings or account.positions))

            if i < n - 1:
                seen[k] = _reveal(seen[k], candles, symbols, i)
                snapshot = ReplaySnapshot(seen[k], symbols, i)
                orders = _call(agent.decide, errors[k], f"decide@{times[i]}", snapshot, account.view(closes))
                pending[k] = _check_orders(orders, errors[k], times[i])

    results = [
        AgentResult(
            name=agent.name,
            metrics=compute_metrics(curves[k], accounts[k].fills, bars_per_year, in_market[k]),
            equity_curve=curves[k],
            fills=list(accounts[k].fills),
            rejections=list(accounts[k].rejections),
            errors=errors[k],
            extra=_call(agent.summary, errors[k], "summary") or {},
        )
        for k, agent in enumerate(agents)
    ]
    closes_by_symbol = {s: [c.close for c in candles[s]] for s in symbols}
    bench_curve = benchmark_curve(closes_by_symbol, times, starting_cash)
    bench = compute_metrics(bench_curve, [], bars_per_year)

    return BacktestResult(
        benchmark_curve=bench_curve,
        symbols=symbols,
        start_time=times[0],
        end_time=times[-1],
        n_bars=n,
        starting_cash=starting_cash,
        cost=cost,
        benchmark=bench,
        agents=results,
    )


def _validate(candles: Mapping[str, Sequence[Candle]], agents: Sequence[Agent]) -> tuple[str, ...]:
    if not candles:
        raise ValueError("No candles supplied")
    if not agents:
        raise ValueError("No agents supplied")
    names = [a.name for a in agents]
    duplicates = sorted({n for n in names if names.count(n) > 1})
    if duplicates:
        raise ValueError(f"Agent names must be unique; duplicated: {', '.join(duplicates)}")

    symbols = tuple(candles)
    times = [c.open_time for c in candles[symbols[0]]]
    if len(times) < 2:
        raise ValueError("Need at least 2 bars to run a backtest")
    if any(b <= a for a, b in zip(times, times[1:])):
        raise ValueError(f"{symbols[0]} bars must be strictly increasing in time")
    for s in symbols:
        series = candles[s]
        if [c.open_time for c in series] != times:
            raise ValueError(f"{s} timestamps differ from {symbols[0]}; align them first (data.load_aligned)")
        for c in series:
            if c.symbol != s:
                raise ValueError(f"Bars under key {s!r} carry a different symbol")
            if not _sane(c):
                raise ValueError(f"{s} bar at {c.open_time} has invalid prices (need 0 < low <= open, close <= high)")
    return symbols


def _sane(c: Candle) -> bool:
    prices = (c.open, c.high, c.low, c.close)
    return (
        all(math.isfinite(p) for p in prices)
        and 0 < c.low <= min(c.open, c.close)
        and max(c.open, c.close) <= c.high
    )


def _reveal(
    record: dict[str, list[Candle]], candles: Mapping[str, tuple[Candle, ...]], symbols: tuple[str, ...], i: int
) -> dict[str, list[Candle]]:
    """Add bar i to an agent's record of closed bars, rebuilding it if the agent altered it."""
    intact = isinstance(record, dict) and all(
        isinstance(record.get(s), list) and len(record[s]) == i
        and (i == 0 or record[s][-1] is candles[s][i - 1])
        for s in symbols
    )
    if not intact:
        record = {s: list(candles[s][:i]) for s in symbols}
    for s in symbols:
        record[s].append(candles[s][i])
    return record


def _execute(broker: Broker, account: Account, order: Order, bars: Mapping[str, Candle], time: int) -> Fill | Rejection:
    """Route an order to the bar of the symbol it trades."""
    if isinstance(order, ClosePosition):
        position = account.positions.get(order.position_id)
        if position is None:
            return _reject(account, order, time, f"No open position with id {order.position_id}")
        return broker.execute(account, order, bars[position.symbol], time)

    if order.symbol not in bars:
        return _reject(account, order, time, f"Unknown symbol {order.symbol!r}")
    return broker.execute(account, order, bars[order.symbol], time)


def _reject(account: Account, order: Order, time: int, reason: str) -> Rejection:
    rejection = Rejection(time=time, order=order, reason=reason)
    account.rejections.append(rejection)
    return rejection


def _check_orders(orders: Any, errors: list[str], time: int) -> list[Order]:
    if orders is None:
        return []
    if not isinstance(orders, (list, tuple)):
        errors.append(f"decide@{time}: expected a list of orders, got {type(orders).__name__}")
        return []
    valid = [o for o in orders if isinstance(o, (MarketOrder, OpenPosition, ClosePosition))]
    if len(valid) != len(orders):
        errors.append(f"decide@{time}: ignored {len(orders) - len(valid)} item(s) that are not orders")
    return valid


def _call(fn, errors: list[str], where: str, *args):
    try:
        return fn(*args)
    except Exception:  # an agent bug must not crash the whole run
        errors.append(f"{where}: {traceback.format_exc(limit=3).strip()}")
        return None


def _jsonable(value: Any) -> Any:
    """Enums become their values and NaN/inf become None, so the output is strict JSON."""
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value
