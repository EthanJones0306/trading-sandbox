"""Command line: python -m sandbox {download,run,demo,agents}."""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from . import data
from .agents import REGISTRY, make_agent
from .agents.llm import DEFAULT_MODEL, LLMAgent
from .portfolio import WeightStrategy
from .replay import BacktestResult, run_backtest
from .types import Agent, CostModel

DEFAULT_DB = "data/market.db"
DEFAULT_LLM_CACHE = "data/llm_cache"


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return args.handler(args)
    except (ValueError, data.BinanceError, OSError, sqlite3.Error) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m sandbox", description="Trading agent sandbox")
    sub = p.add_subparsers(required=True, metavar="command")

    dl = sub.add_parser("download", help="Download historical candles from Binance into the local store")
    _market_args(dl)
    dl.set_defaults(handler=_cmd_download)

    run = sub.add_parser("run", help="Backtest agents on stored candles")
    _market_args(run)
    _run_args(run)
    run.set_defaults(handler=_cmd_run)

    demo = sub.add_parser("demo", help="Backtest agents on synthetic prices (no network)")
    demo.add_argument("--symbols", nargs="+", default=["AAA", "BBB", "CCC"])
    demo.add_argument("--interval", default="1h")
    demo.add_argument("--bars", type=int, default=2000)
    demo.add_argument("--seed", type=int, default=0)
    _run_args(demo)
    demo.set_defaults(handler=_cmd_demo)

    ls = sub.add_parser("agents", help="List built-in agents")
    ls.set_defaults(handler=_cmd_agents)
    return p


def _market_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--symbols", nargs="+", required=True, help="e.g. BTCUSDT ETHUSDT")
    p.add_argument("--interval", default="1h", help=f"one of {', '.join(data.INTERVAL_MS)}")
    p.add_argument("--start", required=True, help="UTC date, e.g. 2025-01-01")
    p.add_argument("--end", required=True, help="UTC date, exclusive")
    p.add_argument("--db", default=DEFAULT_DB, help=f"candle store path (default {DEFAULT_DB})")


def _run_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--agents", nargs="+", default=list(REGISTRY),
                   help="agent specs, e.g. buy_and_hold sma_crossover:fast=10,slow=30")
    p.add_argument("--cash", type=float, default=10_000.0)
    p.add_argument("--fee-bps", type=float, default=CostModel.fee_bps)
    p.add_argument("--slippage-bps", type=float, default=CostModel.slippage_bps)
    p.add_argument("--out", help="write full results JSON here")
    llm = p.add_argument_group("Claude agent (agent spec 'llm', e.g. llm:decide_every=24,max_calls=100)")
    llm.add_argument("--llm-model", default=DEFAULT_MODEL)
    llm.add_argument("--llm-effort", default="medium", choices=["low", "medium", "high", "xhigh", "max"])
    llm.add_argument("--llm-cache", default=DEFAULT_LLM_CACHE,
                     help=f"directory for cached Claude replies (default {DEFAULT_LLM_CACHE}); 'none' disables")


# Parameters accepted in an "llm:..." spec, with how to read each value.
LLM_PARAMS = {
    "decide_every": int,
    "max_calls": int,
    "warmup_days": lambda v: _finite(float(v)),
    "rebalance_threshold": lambda v: _finite(float(v)),
    "anonymize": lambda v: {"1": True, "0": False, "true": True, "false": False}[v.lower()],
    "max_weight": lambda v: _finite(float(v)),
    "target_vol": lambda v: _finite(float(v)),
    "vol_lookback_days": lambda v: _finite(float(v)),
    "risk_parity": lambda v: {"1": True, "0": False, "true": True, "false": False}[v.lower()],
    "risk_lookback_days": lambda v: _finite(float(v)),
    "max_drawdown": lambda v: _finite(float(v)),
    "cooldown_days": lambda v: _finite(float(v)),
}


def _finite(x: float) -> float:
    if not math.isfinite(x):
        raise ValueError(f"{x} is not a finite number")
    return x


def build_agent(spec: str, args) -> Agent:
    """A built-in agent from its spec, or a Claude agent for specs starting with 'llm'."""
    key, _, params = spec.strip().partition(":")
    if key.strip() != "llm":
        agent = make_agent(spec)
        if isinstance(agent, WeightStrategy):  # size orders for the run's actual costs
            agent.cost_rate = (args.fee_bps + args.slippage_bps) / 10_000
        return agent
    kwargs = {}
    for item in filter(None, (p.strip() for p in params.split(","))):
        name, sep, value = (x.strip() for x in item.partition("="))
        if not sep or name not in LLM_PARAMS:
            raise ValueError(f"bad llm parameter {item!r}; valid: {', '.join(LLM_PARAMS)}")
        if name in kwargs:
            raise ValueError(f"llm parameter {name!r} given more than once")
        try:
            kwargs[name] = LLM_PARAMS[name](value)
        except (ValueError, KeyError):
            raise ValueError(f"bad value for llm parameter {name!r}: {value!r}") from None
    cache = None if args.llm_cache.lower() == "none" else args.llm_cache
    return LLMAgent(
        model=args.llm_model, effort=args.llm_effort, cache_dir=cache,
        fee_bps=args.fee_bps, slippage_bps=args.slippage_bps, **kwargs,
    )


def _cmd_download(args) -> int:
    start, end = _range(args)
    with data.CandleStore(args.db) as store:
        data.download(store, args.symbols, args.interval, start, end)
    return 0


def _cmd_run(args) -> int:
    start, end = _range(args)
    symbols = [s.upper() for s in args.symbols]
    with data.CandleStore(args.db) as store:
        candles = data.load_aligned(store, symbols, args.interval, start, end)
    return _backtest(candles, args)


def _cmd_demo(args) -> int:
    candles = data.generate_gbm(args.symbols, args.bars, args.interval, seed=args.seed)
    print(f"Synthetic data: {len(args.symbols)} symbols x {args.bars} {args.interval} bars (seed {args.seed})")
    return _backtest(candles, args)


def _cmd_agents(args) -> int:
    for key, factory in REGISTRY.items():
        print(f"{key:<16} {factory().name}")
    print(f"{'llm':<16} Claude ({DEFAULT_MODEL}) choosing target weights; needs ANTHROPIC_API_KEY")
    return 0


def _range(args) -> tuple[int, int]:
    start, end = data.parse_date(args.start), data.parse_date(args.end)
    if end <= start:
        raise ValueError("--end must be after --start")
    return start, end


def _backtest(candles, args) -> int:
    if not all(math.isfinite(x) for x in (args.cash, args.fee_bps, args.slippage_bps)):
        raise ValueError("--cash, --fee-bps and --slippage-bps must be finite numbers")
    if args.cash <= 0:
        raise ValueError("--cash must be > 0")
    if not (0 <= args.fee_bps < 10_000 and 0 <= args.slippage_bps < 10_000):
        raise ValueError("--fee-bps and --slippage-bps must be between 0 and 10000")
    agents = [build_agent(spec, args) for spec in args.agents]
    for a in agents:
        if isinstance(a, LLMAgent):
            print(f"{a.name}: at most {a.max_calls} Claude API calls; cached replies are reused for free.")
    cost = CostModel(fee_bps=args.fee_bps, slippage_bps=args.slippage_bps)
    result = run_backtest(
        candles, agents,
        bars_per_year=data.bars_per_year(args.interval),
        starting_cash=args.cash,
        cost=cost,
    )
    print(format_leaderboard(result))
    for line in format_llm_usage(result):
        print(line)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result.to_dict(), indent=2, allow_nan=False))
        print(f"\nFull results written to {out}")
    return 0


def format_llm_usage(result: BacktestResult) -> list[str]:
    lines = []
    for r in result.agents:
        x = r.extra
        if "api_calls" not in x:
            continue
        cost = "unknown" if x["est_cost_usd"] is None else f"~${x['est_cost_usd']:.2f}"
        lines += [
            "",
            f"{r.name}: {len(x['decisions'])} decisions, {x['api_calls']} API calls, {x['cache_hits']} cached, "
            f"{x['input_tokens']:,} in / {x['output_tokens']:,} out tokens, cost {cost}",
        ]
        if x["disabled"]:
            lines.append(f"  stopped: {x['disabled']}")
        if x["issues"]:
            lines.append(f"  {len(x['issues'])} issue(s), first: {x['issues'][0]}")
        if r.errors:
            lines.append(f"  {len(r.errors)} error(s), first: {r.errors[0].splitlines()[-1]}")
    return lines


def format_leaderboard(result: BacktestResult) -> str:
    def pct(x):
        return "-" if x is None else f"{x * 100:+.2f}%"

    def num(x):
        return "-" if x is None else f"{x:.2f}"

    header = f"{'#':>2}  {'agent':<30} {'return':>9} {'sharpe':>7} {'max dd':>8} {'trades':>6} {'fees':>9} {'errors':>6}"
    def day(ms):
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")

    lines = [
        f"{result.n_bars} bars ({day(result.start_time)} to {day(result.end_time)} UTC), {', '.join(result.symbols)}, "
        f"fees {result.cost.fee_bps:g}bps, slippage {result.cost.slippage_bps:g}bps",
        "",
        header,
        "-" * len(header),
    ]
    for rank, r in enumerate(result.leaderboard(), 1):
        m = r.metrics
        lines.append(
            f"{rank:>2}  {r.name[:30]:<30} {pct(m.total_return):>9} {num(m.sharpe):>7} "
            f"{('-' if m.max_drawdown is None else f'{m.max_drawdown * 100:.2f}%'):>8} "
            f"{m.n_trades:>6} {m.total_fees:>9.2f} {len(r.errors):>6}"
        )
    b = result.benchmark
    lines.append("-" * len(header))
    lines.append(
        f"{'':>2}  {'benchmark (equal-weight hold)':<30} {pct(b.total_return):>9} {num(b.sharpe):>7} "
        f"{b.max_drawdown * 100:>7.2f}% {'':>6} {'':>9} {'':>6}"
    )
    return "\n".join(lines)
