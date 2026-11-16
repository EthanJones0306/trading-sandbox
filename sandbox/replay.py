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
import bisect
from dataclasses import asdict, dataclass, field, replace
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
    Side,
    Direction,
    FillKind,
)


DAY_MS = 86_400_000
YEAR_MS = 365 * DAY_MS


@dataclass(frozen=True)
class Financing:
    """Margin-account costs for leveraged positions on stocks and ETFs (instead of crypto funding).

    `margin_rate`: yearly interest on borrowed money, i.e. on long exposure beyond the account's
    equity. `borrow_rate`: yearly fee on the value of short positions. Both accrue over calendar
    time between bars (weekends included), taken from the account's cash.
    """
    margin_rate: float = 0.06
    borrow_rate: float = 0.005


DECISION_LOG_MAX = 2000  # most recent trading decisions kept per agent in a result


def _money(value: float) -> str:
    return f"${value:,.0f}" if abs(value) >= 100 else f"${value:,.2f}"


def _short(symbol: str) -> str:
    return symbol[:-4] if symbol.endswith("USDT") else symbol


def _describe(orders: Sequence[Order], account: Account, closes: Mapping[str, float]) -> list[str]:
    """Orders in plain words with their dollar value at the deciding bar's close, e.g. "Buy $1,005 of
    BTC", "Open short ETH: $2,500 at 5x" or "Trim long ADA ($310)". Orders that do the same thing to
    the same asset (e.g. trimming three ADA positions) are merged into one line."""
    merged: dict[tuple, list] = {}  # key -> [template, value or None, quantity]
    for order in orders:
        if isinstance(order, MarketOrder):
            side = order.side.value if isinstance(order.side, Side) else str(order.side)
            key = (side, order.symbol)
            template = side.capitalize() + " {value} of " + _short(order.symbol)
            qty, price = order.quantity, closes.get(order.symbol)
        elif isinstance(order, OpenPosition):
            direction = order.direction.value if isinstance(order.direction, Direction) else str(order.direction)
            key = ("open", direction, order.symbol, order.leverage)
            template = f"Open {direction} {_short(order.symbol)}: {{value}} at {order.leverage:g}x"
            price = closes.get(order.symbol)
            qty = order.quantity if order.quantity is not None else (
                order.margin * order.leverage / price if price else None)
        else:
            position = account.positions.get(order.position_id)
            if position is None:
                key, template, qty, price = ("close", order.position_id), f"Close position {order.position_id}", None, None
            else:
                verb = "Trim" if order.quantity is not None and order.quantity < position.quantity else "Close"
                key = (verb, position.direction.value, position.symbol)
                template = f"{verb} {position.direction.value} {_short(position.symbol)} ({{value}})"
                qty = order.quantity if order.quantity is not None else position.quantity
                price = closes.get(position.symbol)
        value = qty * price if qty is not None and price else None
        if key in merged:
            entry = merged[key]
            entry[1] = None if entry[1] is None or value is None else entry[1] + value
            entry[2] = None if entry[2] is None or qty is None else entry[2] + qty
        else:
            merged[key] = [template, value, qty]
    out = []
    for template, value, qty in merged.values():
        if "{value}" not in template:
            out.append(template)
        elif value is not None:
            out.append(template.format(value=_money(value)))
        else:
            out.append(template.format(value=f"{qty:.6g} units" if qty is not None else "size unknown"))
    return out


class ReplaySnapshot:
    """What an agent sees after bar `index` closes. Implements types.MarketSnapshot.

    The runner builds it over each agent's own record of bars that have already
    closed, so no future bar is reachable through it.

    In a universe run (coins that list or delist at different times) `symbols` holds only the
    symbols trading at this bar, and each symbol's history starts at its first real bar.
    """

    __slots__ = ("_candles", "_index", "_starts", "_funding", "_funding_times", "_funding_end", "symbols", "time",
                 "bars_per_day", "bars_per_year", "perps")

    def __init__(self, candles: Mapping[str, Sequence[Candle]], symbols: tuple[str, ...], index: int,
                 bars_per_day: float | None = None, bars_per_year: float | None = None,
                 starts: Mapping[str, int] | None = None, perps: frozenset[str] | None = None,
                 funding: tuple | None = None):
        self._candles = candles
        # (rates by symbol, their times, end of this bar): funding paid up to now, see `funding`
        self._funding, self._funding_times, self._funding_end = funding or (None, None, None)
        self._index = index
        self._starts = starts
        self.symbols = symbols
        self.time = candles[symbols[0]][index].open_time
        self.bars_per_day = bars_per_day
        self.bars_per_year = bars_per_year
        # Symbols with a perpetual-futures market now (they can be shorted or levered),
        # or None when the run has no funding data (no restriction).
        self.perps = perps

    def _series(self, symbol: str) -> Sequence[Candle]:
        try:
            return self._candles[symbol]
        except KeyError:
            raise KeyError(f"Unknown symbol {symbol!r}; available: {', '.join(self.symbols)}") from None

    def price(self, symbol: str) -> float:
        return self._series(symbol)[self._index].close

    def funding(self, symbol: str, days: float) -> list[tuple[int, float]]:
        """Funding rates of `symbol`'s perpetual future paid in the last `days` days, up to the end
        of the latest closed bar, as (time ms, rate), oldest first. [] without funding data."""
        if self._funding is None:
            return []
        times = self._funding_times.get(symbol) or []
        lo = bisect.bisect_left(times, self._funding_end - days * DAY_MS)
        hi = bisect.bisect_left(times, self._funding_end)
        return list(self._funding[symbol][lo:hi])

    def history(self, symbol: str, lookback: int | None = None) -> Sequence[Candle]:
        series = self._series(symbol)
        end = self._index + 1
        first = self._starts.get(symbol, 0) if self._starts else 0
        if first >= end:  # not listed yet
            return ()
        if lookback is None:
            return tuple(series[first:end])
        if lookback < 0:
            raise ValueError("lookback must be >= 0")
        return tuple(series[max(first, end - lookback):end])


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
    # With a split time: {"split_time", "in_sample", "out_of_sample"}, each
    # {"benchmark": metrics, "agents": {name: metrics}} (None for a side with < 2 bars).
    segments: dict | None = None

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
            **({"segments": self.segments} if self.segments is not None else {}),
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
    listed: Mapping[str, Sequence[bool]] | None = None,
    min_history_bars: int = 0,
    split_time: int | None = None,
    funding: Mapping[str, Sequence[tuple[int, float]]] | None = None,
    financing: Financing | None = None,
) -> BacktestResult:
    """Replay `candles` for every agent and score them.

    Bars before `start_index` are history only (visible to agents, not traded or scored).
    `listed`, `min_history_bars`: a universe run, see Simulation. `split_time`: also score the
    bars before and from that time separately (in-sample / out-of-sample), see `result`.
    `funding`: perpetual-futures funding rates per symbol, see Simulation.

    `candles` maps symbol -> bars, all with identical open_time sequences
    (use sandbox.data.load_aligned). Each agent gets its own account.
    An exception inside an agent is recorded in its result and treated as
    "no orders" for that bar, so one broken agent cannot stop the run.
    """
    _validate(candles, agents, min_bars=2)
    if len(next(iter(candles.values()))) - start_index < 2:
        raise ValueError("Need at least 2 bars after the warmup to run a backtest")
    sim = Simulation(candles, agents, bars_per_year=bars_per_year, starting_cash=starting_cash, cost=cost,
                     benchmark=benchmark, start_index=start_index, listed=listed, min_history_bars=min_history_bars,
                     funding=funding, financing=financing)
    sim.run(decide_on_last=False)  # orders after the final bar could never fill
    return sim.result(split_time=split_time)


class Simulation:
    """Steps every agent through bars one at a time: the engine behind backtests and live trading.

    Bars before `start_index` are history only: agents can see them (e.g. to compute a
    50-day average), but accounts start trading at bar `start_index`. New bars can be
    added with `append`, so a live session advances one closed bar at a time with
    exactly the code a backtest uses.

    Universe runs (`listed` given, e.g. from data.load_universe): symbols may list and stop
    trading at different times. `listed[s][i]` says whether bar i of symbol s is real; the
    first symbol sets the clock and must be real at every bar. A symbol joins what agents
    see (`symbols` of the snapshot) `min_history_bars` bars after its first real bar, and
    leaves after its last. Orders on a bar that is not real are rejected; anything still
    held in a symbol after its last real bar is sold at that bar's close (it was delisted).
    The benchmark defaults to holding the first symbol.

    Funding (`funding` given, symbol -> [(time ms, rate)], e.g. from data.download_funding):
    leveraged positions are treated as perpetual futures. For every funding time inside a bar,
    longs pay and shorts receive rate x the position's value at that bar's close (the reverse
    when the rate is negative), taken from or added to the position's margin, which moves its
    liquidation price; a position whose margin runs out is liquidated. A symbol can only be
    levered or shorted from its first funding time (when its perpetual market opened); symbols
    without funding data can't be at all. Without `funding`, positions pay no funding.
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
        listed: Mapping[str, Sequence[bool]] | None = None,
        min_history_bars: int = 0,
        funding: Mapping[str, Sequence[tuple[int, float]]] | None = None,
        financing: Financing | None = None,
    ):
        symbols = _validate(candles, agents, min_bars=0)
        self._funding = None if funding is None else {
            s: sorted((int(t), float(r)) for t, r in funding.get(s, ())) for s in symbols}
        self._funding_times = None if funding is None else {s: [t for t, _ in v] for s, v in self._funding.items()}
        self._listed, self._first, self._last = _check_listed(listed, candles, symbols)
        if not (isinstance(min_history_bars, int) and min_history_bars >= 0):
            raise ValueError("min_history_bars must be an int >= 0")
        self.min_history_bars = min_history_bars
        if self._listed is not None and benchmark is None:
            benchmark = symbols[0]  # an equal-weight hold of coins that don't exist yet means nothing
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
        self.accounts = [Account(a.name, starting_cash, cross_margin=bool(getattr(a, "cross_margin", False)))
                         for a in self.agents]
        self.funding_paid = [0.0] * len(self.agents)  # net funding paid per agent (negative = received)
        # Per agent: every decision that placed orders, with the agent's reason (see `step`).
        self.decision_logs: list[list[dict]] = [[] for _ in self.agents]
        self.financing = financing
        self.financing_paid = [0.0] * len(self.agents)  # margin interest + short borrow fees paid
        self._prev_time: int | None = None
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
        if self._listed is not None:
            raise ValueError("bars cannot be appended to a universe run")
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
        universe = self._listed is not None
        visible = self._visible(i) if universe else symbols
        perps = None if self._funding is None else frozenset(s for s in visible if self._has_perp(s, time))
        funding_view = None if self._funding is None else (self._funding, self._funding_times, self._bar_end(i, time))

        for k, agent in enumerate(self.agents):
            account, errors = self.accounts[k], self.errors[k]
            if universe:
                for fill in self._delist(account, bars, i, time):
                    _call(agent.on_fill, errors, "on_fill", fill)
            for order in self._pending[k]:
                reason = self._untradable(account, order, i) if universe else None
                if reason is None and isinstance(order, OpenPosition) and not self._has_perp(order.symbol, time):
                    reason = f"{order.symbol} has no perpetual futures market at this time (can't lever or short)"
                if reason is not None:
                    _call(agent.on_reject, errors, "on_reject", _reject(account, order, time, reason))
                    continue
                result = _execute(self._broker, account, order, bars, time)
                if isinstance(result, Fill):
                    _call(agent.on_fill, errors, "on_fill", result)
                else:
                    _call(agent.on_reject, errors, "on_reject", result)
            self._pending[k] = []

            for fill in self._broker.check_liquidations(account, bars, time):
                _call(agent.on_fill, errors, "on_fill", fill)
            if self._funding is not None and account.positions:
                for fill in self._charge_funding(k, account, bars, i, time):
                    _call(agent.on_fill, errors, "on_fill", fill)
            if self.financing is not None and account.positions and self._prev_time is not None:
                self._charge_financing(k, account, closes, time - self._prev_time)

            account.marks = closes
            self.curves[k].append((time, account.equity(closes)))
            self._in_market[k].append(bool(account.holdings or account.positions))

            if decide:
                self._seen[k] = _reveal(self._seen[k], candles, symbols, i)
                snapshot = ReplaySnapshot(self._seen[k], visible, i, self._bars_per_day(), self.bars_per_year,
                                          self._first if universe else None, perps, funding_view)
                orders = _call(agent.decide, errors, f"decide@{time}", snapshot, account.view(closes))
                self._pending[k] = _check_orders(orders, errors, time)
                if self._pending[k]:  # a trade: record why (agents set `reason` while deciding)
                    reason = getattr(agent, "reason", None)
                    self.decision_logs[k].append({
                        "time": time, "orders": _describe(self._pending[k], account, closes),
                        "reason": reason if isinstance(reason, str) and reason else None})
        self._prev_time = time
        self.next_index += 1

    def _segments(self, results: Sequence[AgentResult], bench_curve, split_time: int) -> dict:
        """Metrics before and from `split_time`. The out-of-sample side starts from the last
        equity before the split, so its first bar's return is counted."""
        k_in = {r.name: k for k, r in enumerate(results)}

        def side(lo: int | None, hi: int | None) -> dict | None:
            agents = {}
            for r in results:
                k = k_in[r.name]
                curve = self.curves[k][lo:hi]
                if len(curve) < 2:
                    return None
                t0, t1 = curve[0][0], curve[-1][0]
                fills = [f for f in self.accounts[k].fills if t0 < f.time <= t1]
                try:
                    agents[r.name] = compute_metrics(curve, fills, self.bars_per_year,
                                                     self._in_market[k][lo:hi]).to_dict()
                except ValueError:  # e.g. the agent had lost everything by the split
                    agents[r.name] = None
            bench = bench_curve[lo:hi]
            return {"start_time": bench[0][0], "end_time": bench[-1][0],
                    "benchmark": compute_metrics(bench, [], self.bars_per_year).to_dict(), "agents": agents}

        j = _split_at(bench_curve, split_time)
        return {"split_time": split_time, "in_sample": side(None, j), "out_of_sample": side(max(j - 1, 0), None)}

    def _has_perp(self, symbol: str, time: int) -> bool:
        """Whether `symbol` had a perpetual futures market at `time` (always, without funding data)."""
        if self._funding_times is None:
            return True
        times = self._funding_times.get(symbol)
        return bool(times) and times[0] <= time

    def _charge_financing(self, k: int, account: Account, closes: Mapping[str, float], elapsed_ms: int) -> None:
        """Margin interest on borrowed money and borrow fees on shorts, for `elapsed_ms` of calendar time."""
        years = elapsed_ms / YEAR_MS
        longs = sum(p.quantity * closes[p.symbol] for p in account.positions.values() if p.direction == Direction.LONG)
        shorts = sum(p.quantity * closes[p.symbol] for p in account.positions.values() if p.direction == Direction.SHORT)
        borrowed = max(0.0, longs - account.equity(closes))
        cost = (self.financing.margin_rate * borrowed + self.financing.borrow_rate * shorts) * years
        account.cash -= cost
        self.financing_paid[k] += cost

    def _bar_end(self, i: int, time: int) -> int:
        """When bar i ends: the next bar's open, or one bar's length after its open for the last bar."""
        if i + 1 < self.n_bars:
            return self._candles[self.symbols[0]][i + 1].open_time
        return time + round(DAY_MS / (self._bars_per_day() or 1.0))

    def _charge_funding(self, k: int, account: Account, bars: Mapping[str, Candle], i: int, time: int) -> list[Fill]:
        """Apply the funding payments falling inside bar i to account k's positions."""
        end = self._bar_end(i, time)
        fills = []
        for position_id in sorted(account.positions):
            p = account.positions[position_id]
            times = self._funding_times.get(p.symbol) or []
            lo, hi = bisect.bisect_left(times, max(time, p.opened_at)), bisect.bisect_left(times, end)
            rate = sum(r for _, r in self._funding[p.symbol][lo:hi])
            if not rate:
                continue
            value = p.quantity * bars[p.symbol].close
            paid = rate * value if p.direction == Direction.LONG else -rate * value
            self.funding_paid[k] += paid
            # Paid from the position's margin, which may go below zero while unrealized profit
            # covers it: like an exchange, it is liquidated only once margin + unrealized P&L
            # falls to the maintenance requirement, i.e. the close crosses the new liquidation price.
            margin = p.margin - paid
            m = self.cost.maintenance_rate
            long = p.direction == Direction.LONG
            liq = (p.entry_price * (1 + m) - margin / p.quantity if long
                   else p.entry_price * (1 - m) + margin / p.quantity)
            close = bars[p.symbol].close
            if not account.cross_margin and ((close <= liq) if long else (close >= liq)):
                del account.positions[position_id]
                fill = Fill(time, FillKind.LIQUIDATION, p.symbol, p.quantity, close, 0.0,
                            realized_pnl=-p.margin, position_id=position_id)
                account.fills.append(fill)
                fills.append(fill)
                continue
            account.positions[position_id] = replace(p, margin=margin, liquidation_price=liq)
        return fills

    def _visible(self, i: int) -> tuple[str, ...]:
        """Symbols agents see after bar i: listed long enough, and not past their last real bar."""
        first, last = self._first, self._last
        return tuple(s for k, s in enumerate(self.symbols)
                     if k == 0 or first[s] + self.min_history_bars <= i <= last[s])

    def _untradable(self, account: Account, order: Order, i: int) -> str | None:
        """Why an order can't fill at bar i in a universe run (None if it can)."""
        if isinstance(order, ClosePosition):
            position = account.positions.get(order.position_id)
            symbol = position.symbol if position is not None else None
        else:
            symbol = order.symbol
        if symbol is None or symbol not in self._listed:
            return None  # the usual checks report it
        if self._listed[symbol][i]:
            return None
        if i < self._first[symbol]:
            return f"{symbol} is not trading yet"
        if i > self._last[symbol]:
            return f"{symbol} has stopped trading (delisted)"
        return f"{symbol} has no bar at this time"

    def _delist(self, account: Account, bars: Mapping[str, Candle], i: int, time: int) -> list[Fill]:
        """Sell holdings and close positions in symbols whose last real bar has passed,
        at the last close (placeholder bars hold that price), with the usual costs."""
        fills = []
        for symbol, holding in list(account.holdings.items()):
            if i > self._last.get(symbol, i):
                result = self._broker.execute(account, MarketOrder(symbol, Side.SELL, holding.quantity), bars[symbol], time)
                if isinstance(result, Fill):
                    fills.append(result)
        for position_id, position in list(account.positions.items()):
            if i > self._last.get(position.symbol, i):
                result = self._broker.execute(account, ClosePosition(position_id), bars[position.symbol], time)
                if isinstance(result, Fill):
                    fills.append(result)
        return fills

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

    def result(self, split_time: int | None = None) -> BacktestResult:
        """Scores for the bars processed so far (from start_index). Needs at least one.

        With `split_time`, `segments` also scores the bars before it ("in_sample") and from it
        ("out_of_sample") separately, each as if starting there with the equity it had.
        """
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
            if self._funding is not None:
                extra = {**extra, "funding_paid": round(self.funding_paid[k], 6)}
            if self.financing is not None:
                extra = {**extra, "financing_paid": round(self.financing_paid[k], 6)}
            extra = {**extra, "decision_log": self.decision_logs[k][-DECISION_LOG_MAX:]}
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
        segments = None
        if split_time is not None:
            segments = self._segments(results, bench_curve, split_time)
        return BacktestResult(
            segments=segments,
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


def _split_at(curve: Sequence[tuple[int, float]], split_time: int) -> int:
    return next((j for j, (t, _) in enumerate(curve) if t >= split_time), len(curve))


def _check_listed(listed, candles, symbols):
    """(listed, first real index, last real index) per symbol, or (None, None, None)."""
    if listed is None:
        return None, None, None
    if set(listed) != set(symbols):
        raise ValueError("listed needs exactly one entry per symbol")
    n = len(candles[symbols[0]])
    out = {s: [bool(x) for x in listed[s]] for s in symbols}
    if any(len(m) != n for m in out.values()):
        raise ValueError("each listed mask needs one entry per bar")
    if not all(out[symbols[0]]):
        raise ValueError(f"the first symbol ({symbols[0]}) sets the clock and needs a real bar at every step")
    first, last = {}, {}
    for s, mask in out.items():
        real = [j for j, x in enumerate(mask) if x]
        if not real:
            raise ValueError(f"{s} has no real bars")
        first[s], last[s] = real[0], real[-1]
    return out, first, last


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
