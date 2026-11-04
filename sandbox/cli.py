"""Command line: python -m sandbox {download,run,demo,agents,serve,live}."""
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
from .envfile import load_env_file
from .agents import REGISTRY, make_agent
from .agents.llm import DEFAULT_MODEL, LLMAgent
from .llm import PROVIDERS
from .portfolio import WeightStrategy
from .swarm import (
    DEFAULT_SPECIALISTS, ClaudeAllocator, EqualAllocator, MomentumAllocator, Swarm, build_swarm,
)
from .replay import BacktestResult, run_backtest
from .types import Agent, CostModel

DEFAULT_DB = "data/market.db"
DEFAULT_LLM_CACHE = "data/llm_cache"
DEFAULT_LIVE_DIR = "data/live"


def main(argv: Sequence[str] | None = None) -> int:
    """Run a command. From the real command line (argv None) a ./.env file is loaded first;
    variables already in the environment win."""
    try:
        if argv is None:
            load_env_file(".env")
        args = _parser().parse_args(argv)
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
    run.set_defaults(handler=_cmd_run, command="run")

    demo = sub.add_parser("demo", help="Backtest agents on synthetic prices (no network)")
    demo.add_argument("--symbols", nargs="+", default=["AAA", "BBB", "CCC"])
    demo.add_argument("--interval", default="1h")
    demo.add_argument("--bars", type=int, default=2000)
    demo.add_argument("--seed", type=int, default=0)
    _run_args(demo)
    demo.set_defaults(handler=_cmd_demo, command="demo")

    ls = sub.add_parser("agents", help="List built-in agents")
    ls.set_defaults(handler=_cmd_agents)

    serve = sub.add_parser("serve", help="Open the results dashboard in your browser (local only)")
    serve.add_argument("--results", default="results", help="directory of results JSON files (default results)")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    serve.set_defaults(handler=_cmd_serve)
    _live_parser(sub)
    return p


def _live_parser(sub) -> None:
    live = sub.add_parser("live", help="Paper-trade agents on live Binance bars")
    cmds = live.add_subparsers(required=True, metavar="live_command")

    start = cmds.add_parser("start", help="Create a live session (does not start the runner)")
    start.add_argument("name", help="session name: lowercase letters, digits, '-' and '_'")
    start.add_argument("--symbols", nargs="+", required=True, help="e.g. BTCUSDT ETHUSDT")
    start.add_argument("--agents", nargs="+", required=True,
                       help="agent specs, e.g. buy_and_hold sma_crossover:fast=10,slow=30")
    start.add_argument("--interval", default="1h", help=f"one of {', '.join(data.INTERVAL_MS)}")
    _cost_args(start)
    start.add_argument("--warmup-days", type=float, default=90.0,
                       help="days of history agents can see before go-live (default 90)")
    _llm_args(start)
    start.add_argument("--replace", action="store_true", help="overwrite an existing session of this name")
    _live_paths(start, db=True)
    start.set_defaults(handler=_cmd_live, live_command="start")

    run = cmds.add_parser("run", help="Run live sessions: replay since go-live, then trade each new closed bar")
    run.add_argument("names", nargs="*", help="sessions to run (or --all)")
    run.add_argument("--all", action="store_true", help="every session, including ones created later")
    run.add_argument("--once", action="store_true", help="catch up to the latest closed bar and exit")
    run.add_argument("--poll-seconds", type=float, default=30.0, help="longest wait between checks (default 30)")
    _live_paths(run, db=True)
    run.set_defaults(handler=_cmd_live, live_command="run")

    ls = cmds.add_parser("list", help="List live sessions and how they are doing")
    _live_paths(ls, db=False)
    ls.set_defaults(handler=_cmd_live, live_command="list")


def _live_paths(p: argparse.ArgumentParser, db: bool) -> None:
    if db:
        p.add_argument("--db", default=DEFAULT_DB, help=f"candle store path (default {DEFAULT_DB})")
    p.add_argument("--live-dir", default=DEFAULT_LIVE_DIR, help=f"session configs (default {DEFAULT_LIVE_DIR})")
    p.add_argument("--results", default="results", help="results directory (default results)")


def _cmd_live(args) -> int:
    from .live import commands  # the live package imports this module, so import it late

    return commands.run(args)


def _cmd_serve(args) -> int:
    from .server import DIST_DIR, make_server

    server = make_server(args.results, args.host, args.port)
    host, port = server.server_address[:2]
    print(f"Dashboard: http://{host}:{port}  (results from {Path(args.results).resolve()})")
    if not (DIST_DIR / "index.html").is_file():
        print("The dashboard isn't built yet: cd frontend && npm install && npm run build")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def _market_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--symbols", nargs="+", required=True, help="e.g. BTCUSDT ETHUSDT")
    p.add_argument("--interval", default="1h", help=f"one of {', '.join(data.INTERVAL_MS)}")
    p.add_argument("--start", required=True, help="UTC date, e.g. 2025-01-01")
    p.add_argument("--end", required=True, help="UTC date, exclusive")
    p.add_argument("--db", default=DEFAULT_DB, help=f"candle store path (default {DEFAULT_DB})")


def _run_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--agents", nargs="+", default=list(REGISTRY),
                   help="agent specs, e.g. buy_and_hold sma_crossover:fast=10,slow=30")
    _cost_args(p)
    p.add_argument("--out", help="write full results JSON here")
    _llm_args(p)


def _cost_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--cash", type=float, default=10_000.0)
    p.add_argument("--fee-bps", type=float, default=CostModel.fee_bps)
    p.add_argument("--slippage-bps", type=float, default=CostModel.slippage_bps)


def _llm_args(p: argparse.ArgumentParser) -> None:
    llm = p.add_argument_group("LLM agent and allocator (agent spec 'llm', e.g. llm:decide_every=24,max_calls=100)")
    llm.add_argument("--llm-provider", default="anthropic", choices=["anthropic", *PROVIDERS],
                     help="anthropic (Claude) or a free OpenAI-compatible provider; keys come from env vars")
    llm.add_argument("--llm-model", default=None,
                     help=f"model id (default: {DEFAULT_MODEL} for anthropic, else the provider's default)")
    llm.add_argument("--llm-base-url", default=None, help="override the provider's API base URL")
    llm.add_argument("--llm-json", default="schema", choices=["schema", "object"],
                     help="non-Claude providers: strict JSON schema (default) or plain JSON mode")
    llm.add_argument("--llm-effort", default="medium", choices=["low", "medium", "high", "xhigh", "max"])
    llm.add_argument("--llm-cache", default=DEFAULT_LLM_CACHE,
                     help=f"directory for cached LLM replies (default {DEFAULT_LLM_CACHE}); 'none' disables")
    swarm = p.add_argument_group(
        "Swarm (agent spec 'swarm', e.g. swarm:allocator=llm,allocate_every_days=7,max_drawdown=0.2)")
    swarm.add_argument("--swarm-specialists", nargs="+", default=None,
                       help=f"specialist agent specs (default: {' '.join(DEFAULT_SPECIALISTS)})")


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
    """A built-in agent from its spec, a Claude agent for 'llm:...', or a swarm for 'swarm:...'."""
    key, _, params = spec.strip().partition(":")
    key = key.strip()
    if key == "swarm":
        return build_swarm_agent(params, args)
    if key != "llm":
        agent = make_agent(spec)
        if isinstance(agent, WeightStrategy):  # size orders for the run's actual costs
            agent.cost_rate = (args.fee_bps + args.slippage_bps) / 10_000
        return agent
    kwargs = _parse_params(params, LLM_PARAMS, "llm")
    return LLMAgent(fee_bps=args.fee_bps, slippage_bps=args.slippage_bps, **_llm_options(args), **kwargs)


def _llm_options(args) -> dict:
    """Provider, model and cache settings shared by the llm agent and the LLM allocator."""
    provider = getattr(args, "llm_provider", "anthropic")
    options = {
        "provider": provider, "model": args.llm_model, "effort": args.llm_effort,
        "cache_dir": None if args.llm_cache.lower() == "none" else args.llm_cache,
    }
    if provider != "anthropic":
        options.update(base_url=getattr(args, "llm_base_url", None), json_mode=getattr(args, "llm_json", "schema"))
    return options


def _parse_params(text: str, allowed: dict, kind: str) -> dict:
    """Parse "a=1,b=2" with one reader per allowed name; clear ValueErrors otherwise."""
    kwargs = {}
    for item in filter(None, (p.strip() for p in text.split(","))):
        name, sep, value = (x.strip() for x in item.partition("="))
        if not sep or name not in allowed:
            raise ValueError(f"bad {kind} parameter {item!r}; valid: {', '.join(allowed)}")
        if name in kwargs:
            raise ValueError(f"{kind} parameter {name!r} given more than once")
        try:
            kwargs[name] = allowed[name](value)
        except (ValueError, KeyError):
            raise ValueError(f"bad value for {kind} parameter {name!r}: {value!r}") from None
    return kwargs


def _int(v: str) -> int:
    return int(v)


# Parameters accepted in a "swarm:..." spec. allocator is equal, momentum or claude.
SWARM_PARAMS = {
    # "llm" uses --llm-provider; "claude" is the same thing (kept for older specs)
    "allocator": lambda v: {"equal": "equal", "momentum": "momentum", "claude": "llm", "llm": "llm"}[v.lower()],
    "allocate_every_days": lambda v: _finite(float(v)),
    "max_specialist": lambda v: _finite(float(v)),
    "top_k": _int,          # momentum allocator
    "max_calls": _int,      # claude allocator
    "rebalance_every": _int,
    "min_trade": lambda v: _finite(float(v)),
    "max_turnover": lambda v: _finite(float(v)),
    **{k: LLM_PARAMS[k] for k in ("max_weight", "target_vol", "vol_lookback_days", "risk_parity",
                                  "risk_lookback_days", "max_drawdown", "cooldown_days")},
}


def build_swarm_agent(params: str, args) -> Swarm:
    """A Swarm from "swarm:allocator=claude,allocate_every_days=7,..." plus --swarm-specialists."""
    kwargs = _parse_params(params, SWARM_PARAMS, "swarm")
    kind = kwargs.pop("allocator", "equal")
    top_k, max_calls = kwargs.pop("top_k", None), kwargs.pop("max_calls", None)
    if top_k is not None and kind != "momentum":
        raise ValueError("top_k only applies to allocator=momentum")
    if max_calls is not None and kind != "llm":
        raise ValueError("max_calls only applies to allocator=llm")
    if kind == "llm":
        allocator = ClaudeAllocator(
            fee_bps=args.fee_bps, slippage_bps=args.slippage_bps, **_llm_options(args),
            **({} if max_calls is None else {"max_calls": max_calls}),
        )
        kind = allocator.label  # "claude" or the provider, e.g. "gemini"
    elif kind == "momentum":
        allocator = MomentumAllocator(**({} if top_k is None else {"top_k": top_k}))
    else:
        allocator = EqualAllocator()
    shown = {"top_k": top_k, "max_calls": max_calls, **kwargs}
    parts = [kind] + [f"{k}={v:g}" if isinstance(v, float) else f"{k}={v}" for k, v in shown.items() if v is not None]
    cost_rate = (args.fee_bps + args.slippage_bps) / 10_000
    if cost_rate >= 0.5:  # shadow books need a full switch (2x value traded) to cost less than everything
        raise ValueError("a swarm needs --fee-bps + --slippage-bps below 5000")
    specialists = getattr(args, "swarm_specialists", None)
    try:
        swarm = build_swarm(allocator, specialists, name=f"Swarm({','.join(parts)})", **kwargs)
    except TypeError as e:  # e.g. a specialist that isn't a weight strategy
        raise ValueError(f"{e} (swarm specialists must be weight strategies, e.g. {DEFAULT_SPECIALISTS[0]})") from None
    swarm.cost_rate = cost_rate
    for book in swarm.books:  # rebuilt at on_start too; keep them consistent before the run
        book.cost_rate = cost_rate
    return swarm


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


def check_costs(cash: float, fee_bps: float, slippage_bps: float) -> None:
    """Raise ValueError unless cash > 0 and both costs are in [0, 10000) bps."""
    if not all(math.isfinite(x) for x in (cash, fee_bps, slippage_bps)):
        raise ValueError("--cash, --fee-bps and --slippage-bps must be finite numbers")
    if cash <= 0:
        raise ValueError("--cash must be > 0")
    if not (0 <= fee_bps < 10_000 and 0 <= slippage_bps < 10_000):
        raise ValueError("--fee-bps and --slippage-bps must be between 0 and 10000")


def llm_budget_lines(agents: Sequence[Agent]) -> list[str]:
    """One line per LLM agent or LLM-allocated swarm: its call budget."""
    lines = []
    for a in agents:
        claude = a if isinstance(a, LLMAgent) else getattr(a, "allocator", None)
        if isinstance(claude, (LLMAgent, ClaudeAllocator)):
            who = "Claude" if claude.provider == "anthropic" else f"{claude.provider} ({claude.llm.model})"
            lines.append(f"{a.name}: at most {claude.max_calls} {who} API calls; cached replies are reused for free.")
    return lines


def resolved_llm_model(provider: str, model: str | None) -> str | None:
    """The model a run uses: the one given, else the provider's default (None if it has none)."""
    return model or (DEFAULT_MODEL if provider == "anthropic" else PROVIDERS[provider].default_model)


def run_metadata(args) -> dict:
    """How a run was made, for the dashboard and for reproducing it."""
    provider = getattr(args, "llm_provider", "anthropic")
    return {
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "command": args.command,
        "interval": args.interval,
        "agents": list(args.agents),
        "swarm_specialists": getattr(args, "swarm_specialists", None),
        "llm_provider": provider,
        "llm_model": resolved_llm_model(provider, args.llm_model),
        "llm_effort": args.llm_effort,
    }


def _backtest(candles, args) -> int:
    check_costs(args.cash, args.fee_bps, args.slippage_bps)
    agents = [build_agent(spec, args) for spec in args.agents]
    for line in llm_budget_lines(agents):
        print(line)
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
        payload = result.to_dict()
        payload["run"] = run_metadata(args)
        out.write_text(json.dumps(payload, allow_nan=False))
        print(f"\nFull results written to {out}")
    return 0


def format_llm_usage(result: BacktestResult) -> list[str]:
    lines = []
    for r in result.agents:
        x = r.extra
        if "api_calls" not in x:
            x = x.get("allocator", {})  # a swarm with a Claude allocator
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
