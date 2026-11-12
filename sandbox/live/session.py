"""One live paper-trading session: replay everything since go-live, then trade each new closed bar.

State is never saved: on load the session replays every stored bar since `started_at` with the
same engine a backtest uses. Bars the session already traded (per its results file) are replayed
with LLM callers offline, so past decisions come only from the cache and a restart never calls
an API for the past; bars it never traded are decided normally.
"""
from __future__ import annotations

import bisect
import json
import sqlite3
import time
from dataclasses import asdict
from pathlib import Path
from typing import Callable, Iterator, Mapping, Sequence

import requests

from sandbox import data
from sandbox.cli import build_agent, daily_schedules, run_metadata
from sandbox.replay import Simulation, _sane
from sandbox.types import Agent, Candle, CostModel

from .config import LiveConfig, bar_open, utc_text
from .files import write_json_atomic

# (symbol, interval, start_ms, end_ms, now_ms=...) -> closed bars, like sandbox.data.fetch_klines
Fetch = Callable[..., list[Candle]]
# What a market-data fetch or the store can raise; recorded in the status and retried next poll.
FETCH_ERRORS = (data.BinanceError, data.TiingoError, requests.RequestException, OSError, sqlite3.Error, ValueError)
# Stock sessions: when the next daily bar isn't there yet (a holiday, or Tiingo is late), poll again
# after this long, so a session of 10 tickers stays far inside Tiingo's free 50 requests an hour.
TIINGO_RETRY_MS = 3_600_000
STOCK_BARS_PER_YEAR = 252.0


def tiingo_fetch(symbol: str, interval: str, start_ms: int, end_ms: int, now_ms: int | None = None) -> list[Candle]:
    """Completed daily bars of a US stock/ETF from Tiingo, with the same shape as fetch_klines."""
    if interval != "1d":
        raise ValueError("Tiingo bars are daily")
    return data.fetch_daily(symbol, start_ms, end_ms, now_ms=now_ms)


def next_trading_day(day_ms: int) -> int:
    """00:00 UTC of the next weekday after the day starting at `day_ms` (holidays aren't known)."""
    day = day_ms + 86_400_000
    while time.gmtime(day / 1000).tm_wday >= 5:  # Saturday or Sunday
        day += 86_400_000
    return day
MAX_ISSUES = 20
# A bar counts as closed only GRACE_MS after its close by the local clock, so a clock running a
# little fast never takes a still-forming bar (and Binance has time to publish it).
GRACE_MS = 20_000


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def _build_agents(config: LiveConfig) -> list[Agent]:
    """The session's agents, with the same once-a-day schedules a backtest on this interval uses."""
    args = config.args()
    agents = [build_agent(spec, args) for spec in config.agents]
    return daily_schedules(agents, config.agents, 86_400_000 / data.interval_ms(config.interval), args)


def check_agents(config: LiveConfig) -> list[Agent]:
    """Build the session's agents once (ValueError for a bad spec or duplicate names)."""
    agents = _build_agents(config)
    Simulation({s: [] for s in config.symbols}, agents, bars_per_year=data.bars_per_year(config.interval))
    return agents


def llm_callers(agents: Sequence[Agent]) -> Iterator[tuple[Agent, object]]:
    """(agent, caller) for every LLM caller: an agent's own `llm` or its allocator's."""
    for agent in agents:
        for owner in (agent, getattr(agent, "allocator", None)):
            caller = getattr(owner, "llm", None)
            if hasattr(caller, "offline"):
                yield agent, caller


def is_permanent(error: Exception | None) -> bool:
    """A Binance error that retrying won't fix (HTTP 4xx, e.g. an invalid symbol)."""
    if isinstance(error, data.TiingoError):
        return "HTTP 4" in str(error) or "Tiingo error" in str(error)
    return isinstance(error, data.BinanceError) and str(error).startswith("HTTP 4")


class LiveSession:
    """A session over a candle store. Construction syncs the store, replays and (by default) writes results."""

    def __init__(
        self,
        config: LiveConfig,
        store: data.CandleStore,
        *,
        results_dir: str | Path = "results",
        fetch: Fetch = data.fetch_klines,
        clock: Callable[[], int] = now_ms,
        log: Callable[[str], None] = print,
        write: bool = True,
        stock_fetch: Fetch | None = None,
    ):
        self.config = config
        self.results_path = Path(results_dir) / f"live-{config.name}.json"
        self.status, self.message, self.issues = "waiting", "ok", []
        self.error: Exception | None = None  # the last fetch/store failure, None after a success
        if config.source == "tiingo":
            fetch = stock_fetch or tiingo_fetch
        self._store, self._fetch, self._clock, self._log = store, fetch, clock, log
        self._retry_at = 0  # stock sessions: no poll before this (ms), after a poll found no new bar
        self._step = data.interval_ms(config.interval)
        self._head_done = False  # has the history before the first stored bar been fetched?
        self._bad_times: set[int] = set()  # bar times skipped for invalid prices (reported once)
        self._reported_llm: set[tuple[str, str]] = set()
        now, end = self._now()
        try:
            self._sync(now, end)
        except FETCH_ERRORS as e:  # trade on what is stored; polls retry
            self._fail(e)
        self._build(end, replay_until=self._recorded_last_bar(end))
        if self.status != "error":
            self.status = self._ok_status()
        self._check_llm()
        n = self.bars_processed
        log(f"{config.name}: " + (f"replayed {n} bar(s) since go-live, {self._best_text()}" if n else
                                  f"waiting for the first bar (opens {utc_text(config.started_at)} UTC)"))
        if write:
            self.write()

    # --- state ----------------------------------------------------------------

    @property
    def bars_processed(self) -> int:
        return self.sim.next_index - self.sim.start_index

    @property
    def last_bar_time(self) -> int | None:
        """Open time of the latest bar traded, or None before the first."""
        return self.sim.curves[0][-1][0] if self.bars_processed else None

    @property
    def next_bar_due(self) -> int:
        """When the next bar closes (ms): the earliest time a poll can find it."""
        last = self.last_bar_time
        if self.config.source == "tiingo":
            # A day's bar is complete once that UTC day has ended; stocks don't trade at weekends.
            day = self.config.started_at if last is None else next_trading_day(last)
            while time.gmtime(day / 1000).tm_wday >= 5:
                day += 86_400_000
            return max(day + self._step, self._retry_at)
        return self.config.started_at + self._step if last is None else last + 2 * self._step

    # --- polling --------------------------------------------------------------

    def poll(self) -> int:
        """Fetch closed bars, trade them and write results; return how many new bars were traded.

        Errors fetching or storing data are recorded in the status, never raised.
        """
        now, end = self._now()
        before = (self.status, self.message)
        previous = self.last_bar_time
        rebuilt = False
        try:
            backfilled = self._sync(now, end)
            if self.bars_processed and not backfilled:
                self._advance(end)
            else:  # rebuild from the store, exactly as a restart would
                self._build(end, replay_until=previous)
                if backfilled:
                    rebuilt = True
                    self._issue("downloaded missing history; rebuilt the session from the store")
        except FETCH_ERRORS as e:
            self._fail(e)
        else:
            self.error = None
            self.status, self.message = self._ok_status(), "ok"
        self._check_llm()
        new = [i for i in range(self.sim.start_index, self.sim.next_index)
               if previous is None or self._time_at(i) > previous]
        if self.config.source == "tiingo":
            self._retry_at = 0 if new else self._clock() + TIINGO_RETRY_MS
        for i in new:
            self._log(f"{self.config.name}: bar {utc_text(self._time_at(i))} UTC, "
                      f"{i - self.sim.start_index + 1} bars, {self._best_text(i)}")
        if new or rebuilt or (self.status, self.message) != before:
            self.write()
        return len(new)

    def _now(self) -> tuple[int, int]:
        """(now, end): the clock minus the grace period, and the open time of the bar forming then."""
        now = self._clock() - GRACE_MS
        return now, bar_open(now, self.config.interval)

    def _sync(self, now: int, end: int) -> bool:
        """Download each symbol's missing bars in [warmup_start, end) into the store.

        Fills after the latest stored bar, and before the earliest until that has succeeded once.
        Gaps in between are left. Returns True if bars were added before a symbol's earliest one.
        Another session or `python -m sandbox download` may have stored some bars already.
        """
        start, backfilled = self.config.warmup_start, False
        for symbol in self.config.symbols:
            coverage = self._store.coverage(symbol, self.config.interval)
            if coverage is None:
                ranges = [(start, end, False)]
            else:
                first, last, _ = coverage
                ranges = [] if self._head_done else [(start, first, True)]
                ranges.append((max(last + self._step, start), end, False))
            for a, b, head in ranges:
                if a < b:
                    # only bars that closed by `end` and lie in the range, whatever the fetcher returns
                    bars = [c for c in self._fetch(symbol, self.config.interval, a, b, now_ms=now)
                            if a <= c.open_time < b]
                    self._store.upsert(self.config.interval, bars)
                    backfilled = backfilled or (head and bool(bars))
        self._head_done = True
        return backfilled

    def _build(self, end: int, replay_until: int | None) -> None:
        """Rebuild the simulation from stored bars in [warmup_start, end) and run it.

        Bars up to `replay_until` were traded before, so LLM callers are offline for them.
        """
        c = self.config
        try:
            candles = data.load_aligned(self._store, c.symbols, c.interval, c.warmup_start, end)
        except ValueError:  # some symbol has no stored bars yet
            candles = {s: [] for s in c.symbols}
        times = [bar.open_time for bar in candles[c.symbols[0]]]
        keep = [i for i, t in enumerate(times) if self._valid(t, {s: candles[s][i] for s in c.symbols})]
        candles = {s: [series[i] for i in keep] for s, series in candles.items()}
        times = [times[i] for i in keep]
        agents = _build_agents(c)
        sim = Simulation(
            candles, agents, starting_cash=c.cash,
            bars_per_year=STOCK_BARS_PER_YEAR if c.source == "tiingo" else data.bars_per_year(c.interval),
            cost=CostModel(fee_bps=c.fee_bps, slippage_bps=c.slippage_bps),
            start_index=bisect.bisect_left(times, c.started_at),
        )
        callers = [caller for _, caller in llm_callers(agents)]
        for caller in callers:
            caller.offline = True
        try:
            while replay_until is not None and sim.next_index < sim.n_bars and times[sim.next_index] <= replay_until:
                sim.step()
        finally:
            for caller in callers:
                caller.offline = False
        sim.run()  # live agents decide on every bar, the last included: those orders fill next bar
        self.sim = sim
        self._latest = {s: series[-1].close for s, series in candles.items() if series}

    def _advance(self, end: int) -> None:
        """Append stored bars after the last one that exist (and are valid) for every symbol, then trade them."""
        c = self.config
        new = {s: {bar.open_time: bar for bar in self._store.load(s, c.interval, self.sim.last_time + self._step, end)}
               for s in c.symbols}
        common = sorted(set.intersection(*(set(bars) for bars in new.values())))
        if not common:
            return
        skipped = sorted(t for t in set().union(*new.values()) if t < common[-1] and t not in set(common))
        if skipped:
            self._issue(f"skipped {len(skipped)} bar time(s) missing for some symbols, "
                        f"first {utc_text(skipped[0])} UTC")
        for t in common:
            bars = {s: new[s][t] for s in c.symbols}
            if self._valid(t, bars):
                self.sim.append(bars)
                self._latest = {s: bar.close for s, bar in bars.items()}
        self.sim.run()

    def _valid(self, time: int, bars: Mapping[str, Candle]) -> bool:
        """Whether every symbol's bar at `time` has sane prices; a bad time is reported once."""
        bad = [s for s, bar in bars.items() if not _sane(bar)]
        if bad and time not in self._bad_times:
            self._bad_times.add(time)
            self._issue(f"skipped bar time {utc_text(time)} UTC: invalid prices for {', '.join(bad)}")
        return not bad

    def _recorded_last_bar(self, end: int) -> int | None:
        """The last bar this session traded before, from its results file.

        Without a readable file for this exact config, every stored bar counts as traded (replayed offline).
        """
        try:
            saved = json.loads(self.results_path.read_text())
            live, run = saved["live"], saved["run"]
            if (live["name"], live["started_at"], run["created_at"]) == (
                    self.config.name, self.config.started_at, self.config.created_at):
                return live["last_bar_time"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return end

    # --- status and results -----------------------------------------------------

    def _ok_status(self) -> str:
        return "running" if self.bars_processed else "waiting"

    def _fail(self, error: Exception) -> None:
        text = str(error).strip()
        message = (f"{type(error).__name__}: {text.splitlines()[0]}" if text else type(error).__name__)[:300]
        if (self.status, self.message) != ("error", message):
            self._issue(message)
            self._log(f"{self.config.name}: error: {message} (retrying on the next poll)")
        self.status, self.message, self.error = "error", message, error

    def _check_llm(self) -> None:
        """Report each LLM caller that stopped (once); it becomes the message if nothing else is wrong."""
        stopped = []
        for agent, caller in llm_callers(self.sim.agents):
            if caller.disabled:
                text = f"{agent.name}: LLM calls stopped ({caller.disabled}); restart the runner to retry"
                stopped.append(text)
                if (agent.name, caller.disabled) not in self._reported_llm:
                    self._reported_llm.add((agent.name, caller.disabled))
                    self._issue(text)
                    self._log(f"{self.config.name}: {text}")
        if stopped and self.status != "error":
            self.message = stopped[0][:300]

    def _issue(self, text: str) -> None:
        self.issues = [*self.issues, f"{utc_text(self._clock())} UTC: {text}"][-MAX_ISSUES:]

    def _time_at(self, index: int) -> int:
        return self.sim.curves[0][index - self.sim.start_index][0]

    def _best_text(self, index: int | None = None) -> str:
        """The leading agent by equity after bar `index` (default: the latest)."""
        j = (self.sim.next_index if index is None else index + 1) - self.sim.start_index - 1
        k = max(range(len(self.sim.agents)), key=lambda k: self.sim.curves[k][j][1])
        ret = self.sim.curves[k][j][1] / self.config.cash - 1
        return f"best {self.sim.agents[k].name} {ret * 100:+.2f}%"

    def payload(self) -> dict:
        """The results file: the normal backtest format plus `run` metadata and a `live` block."""
        c = self.config
        run = {**run_metadata(c.args()), "created_at": c.created_at}
        if self.bars_processed:
            body = self.sim.result().to_dict()
        else:
            body = {"symbols": list(c.symbols), "start_time": c.started_at, "end_time": None, "n_bars": 0,
                    "starting_cash": c.cash, "cost": asdict(self.sim.cost), "benchmark": None,
                    "benchmark_curve": [], "agents": []}
        return {**body, "run": run, "live": {
            "name": c.name,
            "status": self.status,
            "started_at": c.started_at,
            "interval": c.interval,
            "last_bar_time": self.last_bar_time,
            "next_bar_due": self.next_bar_due,
            "updated_at": self._clock(),
            "bars_processed": self.bars_processed,
            "latest_prices": dict(self._latest),
            "message": self.message,
            "issues": list(self.issues),
        }}

    def write(self) -> None:
        write_json_atomic(self.results_path, self.payload())
