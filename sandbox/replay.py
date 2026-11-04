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
from .data.intervals import calendar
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

    __slots__ = ("_candles", "_index", "symbols", "time", "bars_per_day", "bars_per_year")

    def __init__(self, candles: Mapping[str, Sequence[Candle]], symbols: tuple[str, ...], index: int,
                 bars_per_day: float | None = None, bars_per_year: float | None = None):
        self._candles = candles
        self._index = index
        self.symbols = symbols
        self.time = candles[symbols[0]][index].open_time
        self.bars_per_day = bars_per_day
        self.bars_per_year = bars_per_year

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
    benchmark_symbol: str | None = None  # None = equal-weight hold of every symbol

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
            "benchmark_symbol": self.benchmark_symbol,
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
    benchmark: str | None = None,
    start_index: int = 0,
) -> BacktestResult:
    """Replay `candles` for every agent and score them.

    Bars before `start_index` are history only (visible to agents, not traded or scored).

    `candles` maps symbol -> bars, all with identical open_time sequences
    (use sandbox.data.load_aligned). Each agent gets its own account.
    An exception inside an agent is recorded in its result and treated as
    "no orders" for that bar, so one broken agent cannot stop the run.
    """
    _validate(candles, agents, min_bars=2)
    if len(next(iter(candles.values()))) - start_index < 2:
        raise ValueError("Need at least 2 bars after the warmup to run a backtest")
    sim = Simulation(candles, agents, bars_per_year=bars_per_year, starting_cash=starting_cash, cost=cost,
                     benchmark=benchmark, start_index=start_index)
    sim.run(decide_on_last=False)  # orders after the final bar could never fill
    return sim.result()


class Simulation:
    """Steps every agent through bars one at a time: the engine behind backtests and live trading.

    Bars before `start_index` are history only: agents can see them (e.g. to compute a
    50-day average), but accounts start trading at bar `start_index`. New bars can be
    added with `append`, so a live session advances one closed bar at a time with
    exactly the code a backtest uses.
    """

    def __init__(
        self,
        candles: Mapping[str, Sequence[Candle]],
        agents: Sequence[Agent],
        *,
        bars_per_year: float,
        starting_cash: float = 10_000.0,
        cost: CostModel = CostModel(),
        start_index: int = 0,
        benchmark: str | None = None,
    ):
        symbols = _validate(candles, agents, min_bars=0)
        if not 0 <= start_index <= len(candles[symbols[0]]):
            raise ValueError(f"start_index must be between 0 and the number of bars, got {start_index}")
        self.symbols = symbols
        self.agents = list(agents)
        self.bars_per_year = bars_per_year
        self.starting_cash = starting_cash
        self.cost = cost
        self.start_index = start_index
        self.next_index = start_index  # the next bar to process
        self.bars_per_day: float | None = None  # measured once there are 2 bars
        self.benchmark_symbol = benchmark
        if benchmark is not None and benchmark not in symbols:
            raise ValueError(f"benchmark {benchmark!r} is not one of the symbols ({', '.join(symbols)})")
        # Private copies: nothing an agent does can change the prices orders fill at.
        self._candles: dict[str, list[Candle]] = {s: list(candles[s]) for s in symbols}
        self._broker = Broker(cost)
        n_agents = len(self.agents)
        self.accounts = [Account(a.name, starting_cash) for a in self.agents]
        # Each agent's own record of closed bars; its snapshots read only from this.
        self._seen: list[dict[str, list[Candle]]] = [{s: [] for s in symbols} for _ in range(n_agents)]
        self.curves: list[list[tuple[int, float]]] = [[] for _ in range(n_agents)]
        self._in_market: list[list[bool]] = [[] for _ in range(n_agents)]
        self.errors: list[list[str]] = [[] for _ in range(n_agents)]
        self._pending: list[list[Order]] = [[] for _ in range(n_agents)]
        for k, agent in enumerate(self.agents):
            _call(agent.on_start, self.errors[k], "on_start", symbols)

    @property
    def n_bars(self) -> int:
        """Bars available, including history before start_index."""
        return len(self._candles[self.symbols[0]])

    @property
    def last_time(self) -> int | None:
        series = self._candles[self.symbols[0]]
        return series[-1].open_time if series else None

    def append(self, bars: Mapping[str, Candle]) -> None:
        """Add the next closed bar for every symbol (same open_time, later than the last bar)."""
        if set(bars) != set(self.symbols):
            raise ValueError(f"need one bar for each of {', '.join(self.symbols)}")
        times = {c.open_time for c in bars.values()}
        if len(times) != 1:
            raise ValueError("bars must share one open_time")
        (time,) = times
        if self.last_time is not None and time <= self.last_time:
            raise ValueError(f"bar at {time} is not after the last bar ({self.last_time})")
        for s, c in bars.items():
            if c.symbol != s or not _sane(c):
                raise ValueError(f"{s} bar at {time} is invalid")
        for s in self.symbols:
            self._candles[s].append(bars[s])

    def step(self, decide: bool = True) -> None:
        """Process bar `next_index`: fill pending orders at its open, check liquidations,
        mark equity at its close, then (if `decide`) collect orders for the next bar."""
        i = self.next_index
        if i >= self.n_bars:
            raise IndexError("no bar left to process")
        candles, symbols = self._candles, self.symbols
        time = candles[symbols[0]][i].open_time
        bars = {s: candles[s][i] for s in symbols}
        closes = {s: bars[s].close for s in symbols}

        for k, agent in enumerate(self.agents):
            account, errors = self.accounts[k], self.errors[k]
            for order in self._pending[k]:
                result = _execute(self._broker, account, order, bars, time)
                if isinstance(result, Fill):
                    _call(agent.on_fill, errors, "on_fill", result)
                else:
                    _call(agent.on_reject, errors, "on_reject", result)
            self._pending[k] = []

            for fill in self._broker.check_liquidations(account, bars, time):
                _call(agent.on_fill, errors, "on_fill", fill)

            self.curves[k].append((time, account.equity(closes)))
            self._in_market[k].append(bool(account.holdings or account.positions))

            if decide:
                self._seen[k] = _reveal(self._seen[k], candles, symbols, i)
                snapshot = ReplaySnapshot(self._seen[k], symbols, i, self._bars_per_day(), self.bars_per_year)
                orders = _call(agent.decide, errors, f"decide@{time}", snapshot, account.view(closes))
                self._pending[k] = _check_orders(orders, errors, time)
        self.next_index += 1

    def _bars_per_day(self) -> float | None:
        """Bars per day measured from the data so far (median gap; see data.intervals.calendar).

        Re-measured on every call until 50 gaps exist, so one odd early gap can't fix it for
        the whole run; the same bars give the same answer in a backtest, live or on restart.
        """
        if self.bars_per_day is not None:
            return self.bars_per_day
        if self.n_bars < 2:
            return None
        times = [c.open_time for c in self._candles[self.symbols[0]][:2000]]
        measured = calendar(times)[0]
        if self.n_bars > 50:
            self.bars_per_day = measured
        return measured

    def run(self, decide_on_last: bool = True) -> None:
        """Process every bar not yet processed."""
        while self.next_index < self.n_bars:
            self.step(decide=decide_on_last or self.next_index < self.n_bars - 1)

    def result(self) -> BacktestResult:
        """Scores for the bars processed so far (from start_index). Needs at least one."""
        if self.next_index <= self.start_index:
            raise ValueError("no bars processed yet")
        symbols, first, last = self.symbols, self.start_index, self.next_index
        times = [c.open_time for c in self._candles[symbols[0]][first:last]]
        results = []
        for k, agent in enumerate(self.agents):
            # summary() errors belong to this result only, so writing results every bar
            # (live mode) never piles up copies of the same error.
            summary_errors: list[str] = []
            extra = _call(agent.summary, summary_errors, "summary") or {}
            results.append(AgentResult(
                name=agent.name,
                metrics=compute_metrics(self.curves[k], self.accounts[k].fills, self.bars_per_year,
                                        self._in_market[k]),
                equity_curve=list(self.curves[k]),
                fills=list(self.accounts[k].fills),
                rejections=list(self.accounts[k].rejections),
                errors=list(self.errors[k]) + summary_errors,
                extra=extra,
            ))
        # The benchmark holds one symbol (e.g. SPY) or, by default, every symbol equally.
        bench_symbols = (self.benchmark_symbol,) if self.benchmark_symbol else symbols
        closes_by_symbol = {s: [c.close for c in self._candles[s][first:last]] for s in bench_symbols}
        bench_curve = benchmark_curve(closes_by_symbol, times, self.starting_cash)
        return BacktestResult(
            benchmark_curve=bench_curve,
            symbols=symbols,
            start_time=times[0],
            end_time=times[-1],
            n_bars=len(times),
            starting_cash=self.starting_cash,
            cost=self.cost,
            benchmark=compute_metrics(bench_curve, [], self.bars_per_year),
            agents=results,
            benchmark_symbol=self.benchmark_symbol,
        )


def _validate(candles: Mapping[str, Sequence[Candle]], agents: Sequence[Agent], min_bars: int) -> tuple[str, ...]:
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
    if len(times) < min_bars:
        raise ValueError(f"Need at least {min_bars} bars to run a backtest")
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
