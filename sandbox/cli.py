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
from .data.intervals import calendar
from .envfile import load_env_file
from .agents import REGISTRY, make_agent
from .agents.basis_trade import BasisTrade
from .agents.llm import DEFAULT_MODEL, LLMAgent
from .llm import PROVIDERS, parse_fallbacks
from .portfolio import WeightStrategy
from .portfolio.leverage import LeveragedStrategy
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
    except (ValueError, data.BinanceError, data.TiingoError, OSError, sqlite3.Error) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m sandbox", description="Trading agent sandbox")
    sub = p.add_subparsers(required=True, metavar="command")

    dl = sub.add_parser("download", help="Download historical candles (Binance crypto, or Tiingo stocks/ETFs)")
    _market_args(dl)
    dl.add_argument("--source", choices=["binance", "tiingo"], default="binance",
                    help="binance: crypto, any interval, no key. tiingo: stocks/ETFs, daily (--interval 1d), "
                         "dividend- and split-adjusted; needs TIINGO_API_KEY in .env")
    dl.add_argument("--funding", action="store_true",
                    help="also download Binance perpetual-futures funding rates (for leveraged and short "
                         "strategies; --source binance only)")
    dl.set_defaults(handler=_cmd_download)

    run = sub.add_parser("run", help="Backtest agents on stored candles")
    _market_args(run)
    run.add_argument("--warmup-days", type=float, default=0.0,
                     help="days of history before --start that strategies can see but don't trade (default 0)")
    run.add_argument("--universe", action="store_true",
                     help="symbols may list and delist at different times (e.g. 30 coins since 2018): the first "
                          "symbol sets the clock and is the anchor and default benchmark; others join when listed")
    run.add_argument("--funding", action="store_true",
                     help="charge perpetual-futures funding on leveraged and short positions, from rates stored "
                          "by `download --funding`; coins can then only be levered or shorted once their "
                          "perpetual market existed")
    run.add_argument("--margin-rate", type=float, default=None,
                     help="stocks/ETFs: yearly interest on borrowed money for leveraged longs (e.g. 0.06), "
                          "instead of crypto funding")
    run.add_argument("--borrow-rate", type=float, default=None,
                     help="stocks/ETFs: yearly fee on short positions (e.g. 0.005; default 0.005 with --margin-rate)")
    run.add_argument("--min-history-days", type=float, default=30.0,
                     help="with --universe: days a symbol must have traded before agents see it (default 30)")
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
    serve.add_argument("--manual-ledger", default="data/manual/trades.jsonl",
                       help="your paper-trade ledger (the dashboard's Ethan's trades page)")
    serve.set_defaults(handler=_cmd_serve)
    _live_parser(sub)
    from .research.commands import add_parser as research_parser

    research_parser(sub)
    from .polymarket.commands import add_parser as polymarket_parser

    polymarket_parser(sub)
    _mytrades_parser(sub)
    from .audit import add_parser as audit_parser

    audit_parser(sub, DEFAULT_DB)
    return p


def _mytrades_parser(sub) -> None:
    mt = sub.add_parser("mytrades", help="Your own paper trades, logged at live prices (Ethan's trades)")
    cmds = mt.add_subparsers(required=True, metavar="mt_command", dest="mt_command")
    o = cmds.add_parser("open", help="open a paper position at the live price, e.g. open NVDA short 1000")
    o.add_argument("symbol", help="stock/ETF ticker (NVDA) or crypto pair (BTCUSDT)")
    o.add_argument("side", choices=["long", "short"])
    o.add_argument("amount", type=float, help="position size in dollars")
    o.add_argument("--note", default="", help="why you're taking it")
    o.add_argument("--stop", type=float, default=None, help="flag when the price reaches this level")
    o.add_argument("--target", type=float, default=None)
    c = cmds.add_parser("close", help="close a position at the live price")
    c.add_argument("id")
    c.add_argument("--note", default="")
    cmds.add_parser("list", help="every trade with its P&L")
    for p in (o, c, *cmds.choices.values()):
        if not any(a.dest == "ledger" for a in p._actions):
            p.add_argument("--ledger", default="data/manual/trades.jsonl")
    mt.set_defaults(handler=_cmd_mytrades)


def _cmd_mytrades(args) -> int:
    from .manual import trades as manual

    try:
        if args.mt_command == "open":
            t = manual.open_trade(args.ledger, symbol=args.symbol, side=args.side, amount=args.amount,
                                  note=args.note, stop=args.stop, target=args.target)
            print(f"opened {t['id']}: {t['side']} {t['symbol']} ${t['amount']:,.2f} at {t['price']:,.6g} "
                  f"({t['source']}), fee ${t['fee']:.2f}")
            return 0
        if args.mt_command == "close":
            c = manual.close_trade(args.ledger, args.id, note=args.note)
            print(f"closed {args.id} at {c['price']:,.6g}: P&L ${c['pnl']:+,.2f}")
            return 0
    except manual.TradeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    b = manual.book(args.ledger)
    for t in b["trades"]:
        pnl = "-" if t["pnl"] is None else f"${t['pnl']:+,.2f} ({t['result']:+.1%})"
        flag = f" [{t['hit']} hit]" if t.get("hit") else ""
        print(f"{t['id']} {t['status']:6} {t['side']:5} {t['symbol']:9} ${t['amount']:>10,.2f} in at "
              f"{t['price']:,.6g} | {pnl}{flag} | {t['note'][:60]}")
    s = b["summary"]
    print(f"open P&L ${s['open_pnl']:+,.2f} on {s['open']} open; realized ${s['realized_pnl']:+,.2f} on {s['closed']} closed")
    return 0


def _live_parser(sub) -> None:
    live = sub.add_parser("live", help="Paper-trade agents on live Binance bars")
    cmds = live.add_subparsers(required=True, metavar="live_command")

    start = cmds.add_parser("start", help="Create a live session (does not start the runner)")
    start.add_argument("name", help="session name: lowercase letters, digits, '-' and '_'")
    start.add_argument("--symbols", nargs="+", required=True, help="e.g. BTCUSDT ETHUSDT")
    start.add_argument("--agents", nargs="+", required=True,
                       help="agent specs, e.g. buy_and_hold sma_crossover:fast=10,slow=30")
    start.add_argument("--interval", default=None,
                       help=f"one of {', '.join(data.INTERVAL_MS)} (default 1h for crypto, 1d for stocks)")
    start.add_argument("--source", choices=["binance", "tiingo"], default="binance",
                       help="binance: crypto pairs. tiingo: US stocks/ETFs on daily bars (needs TIINGO_API_KEY)")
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

    server = make_server(args.results, args.host, args.port, manual_ledger=args.manual_ledger)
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
    p.add_argument("--split", default=None, metavar="DATE",
                   help="also score before and from this date separately (in-sample / out-of-sample)")
    p.add_argument("--benchmark", default=None, metavar="SYMBOL",
                   help="benchmark = holding this one symbol (e.g. SPY); default: equal-weight hold of all symbols")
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
    llm.add_argument("--llm-fallback", nargs="+", default=[], metavar="PROVIDER[=MODEL]",
                     help="providers to try in order when the main one runs out of quota or fails, "
                          "e.g. --llm-provider groq --llm-fallback mistral gemini")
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
    "brief": lambda v: {"1": True, "0": False, "true": True, "false": False}[v.lower()],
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
        if isinstance(agent, (WeightStrategy, LeveragedStrategy, BasisTrade)):  # size orders for the run's costs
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
        "fallback_providers": llm_fallbacks(args),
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
    "brief": LLM_PARAMS["brief"],  # llm allocator: add the market research briefing to its prompt
    "regime_days": _int,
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
    brief = kwargs.pop("brief", None)
    if brief is not None and kind != "llm":
        raise ValueError("brief only applies to allocator=llm")
    if top_k is not None and kind != "momentum":
        raise ValueError("top_k only applies to allocator=momentum")
    if max_calls is not None and kind != "llm":
        raise ValueError("max_calls only applies to allocator=llm")
    if kind == "llm":
        allocator = ClaudeAllocator(
            fee_bps=args.fee_bps, slippage_bps=args.slippage_bps, **_llm_options(args),
            **({} if max_calls is None else {"max_calls": max_calls}),
            brief=bool(brief),
        )
        kind = allocator.label  # "claude" or the provider, e.g. "gemini"
    elif kind == "momentum":
        allocator = MomentumAllocator(**({} if top_k is None else {"top_k": top_k}))
    else:
        allocator = EqualAllocator()
    shown = {"top_k": top_k, "max_calls": max_calls, "brief": int(brief) if brief else None, **kwargs}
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
        data.download(store, args.symbols, args.interval, start, end, source=args.source)
        if getattr(args, "funding", False):
            if args.source != "binance":
                raise ValueError("--funding needs --source binance")
            data.download_funding(store, args.symbols, start, end)
    return 0


def _cmd_run(args) -> int:
    start, end = _range(args)
    symbols = [s.upper() for s in args.symbols]
    warmup = args.warmup_days
    if not (math.isfinite(warmup) and 0 <= warmup <= 3650):
        raise ValueError("--warmup-days must be between 0 and 3650")
    # Load generously (stock markets close ~1/3 of calendar days), then keep exactly
    # ceil(warmup x bars per day) bars before --start: warmup days count the same "days"
    # the strategies' lookbacks do (trading days on stock data, calendar days on crypto).
    load_from = start - int(2 * warmup * 86_400_000) - 7 * 86_400_000
    listed = None
    with data.CandleStore(args.db) as store:
        if getattr(args, "universe", False):
            candles, listed, notes = data.load_universe(store, symbols, args.interval, load_from, end)
            for note in notes:
                print(f"universe: {note}")
        else:
            candles = data.load_aligned(store, symbols, args.interval, load_from, end)
        funding = None
        if getattr(args, "funding", False):
            funding = {s: store.load_funding(s, load_from, end) for s in candles}
            missing = sorted(s for s, rates in funding.items() if not rates)
            if missing:
                print(f"funding: no perpetual market data for {', '.join(missing)}: they can't be levered or shorted")
    first_series = next(iter(candles.values()))
    start_index = next((i for i, c in enumerate(first_series) if c.open_time >= start), None)
    if start_index is None:
        raise ValueError("no bars on or after --start")
    if start_index:
        per_day = calendar([c.open_time for c in first_series])[0] if len(first_series) >= 2 else 1.0
        keep = min(start_index, math.ceil(warmup * per_day))
        candles = {s: series[start_index - keep:] for s, series in candles.items()}
        if listed is not None:
            listed = {s: mask[start_index - keep:] for s, mask in listed.items()}
            # A symbol whose life ended before the kept history has nothing left to show.
            gone = [s for s, mask in listed.items() if not any(mask)]
            for s in gone:
                print(f"universe: {s}: stopped trading before the run, left out")
                del candles[s], listed[s]
        start_index = keep
    min_history_bars = 0
    if listed is not None:
        days = args.min_history_days
        if not (math.isfinite(days) and 0 <= days <= 3650):
            raise ValueError("--min-history-days must be between 0 and 3650")
        first_series = next(iter(candles.values()))
        per_day = calendar([c.open_time for c in first_series])[0] if len(first_series) >= 2 else 1.0
        min_history_bars = math.ceil(days * per_day)
    # Bars before --start are history only: strategies can look back on them, but trading
    # and scoring start at --start, the same for every agent and the benchmark.
    return _backtest(candles, args, start_index=start_index, listed=listed, min_history_bars=min_history_bars,
                     funding=funding)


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
            backups = getattr(claude.llm, "providers", [])[1:]
            if backups:
                who += f", then {' then '.join(backups)} when it runs out,"
            lines.append(f"{a.name}: at most {claude.max_calls} {who} API calls; cached replies are reused for free.")
    return lines


def resolved_llm_model(provider: str, model: str | None) -> str | None:
    """The model a run uses: the one given, else the provider's default (None if it has none)."""
    return model or (DEFAULT_MODEL if provider == "anthropic" else PROVIDERS[provider].default_model)


def llm_fallbacks(args) -> list[tuple[str, str]]:
    """--llm-fallback as (provider, model) pairs, models resolved; the main provider may not repeat."""
    fallbacks = parse_fallbacks(getattr(args, "llm_fallback", None) or [])
    provider = getattr(args, "llm_provider", "anthropic")
    if any(p == provider for p, _ in fallbacks):
        raise ValueError(f"--llm-fallback repeats the main provider {provider!r}")
    return fallbacks


def run_metadata(args) -> dict:
    """How a run was made, for the dashboard and for reproducing it."""
    provider = getattr(args, "llm_provider", "anthropic")
    fallbacks = llm_fallbacks(args)
    meta = {
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "command": args.command,
        "interval": args.interval,
        "agents": list(args.agents),
        "swarm_specialists": getattr(args, "swarm_specialists", None),
        "llm_provider": provider,
        "llm_model": resolved_llm_model(provider, args.llm_model),
        "llm_effort": args.llm_effort,
        "benchmark": (getattr(args, "benchmark", None) or "").upper() or None,
    }
    if getattr(args, "universe", False):
        meta["universe"] = {"min_history_days": args.min_history_days}
    if getattr(args, "split", None):
        meta["split"] = args.split
    if getattr(args, "funding", False):
        meta["funding"] = True
    if getattr(args, "margin_rate", None) is not None or getattr(args, "borrow_rate", None) is not None:
        meta["financing"] = {"margin_rate": args.margin_rate if args.margin_rate is not None else 0.06,
                             "borrow_rate": args.borrow_rate if args.borrow_rate is not None else 0.005}
    if fallbacks:  # only when used, so older results keep their shape
        meta["llm_fallbacks"] = [f"{p}={m}" for p, m in fallbacks]
    return meta


def _backtest(candles, args, start_index: int = 0, listed=None, min_history_bars: int = 0, funding=None) -> int:
    check_costs(args.cash, args.fee_bps, args.slippage_bps)
    benchmark = getattr(args, "benchmark", None)
    if benchmark is not None:
        benchmark = next((s for s in candles if s.upper() == benchmark.upper()), benchmark.upper())
        if benchmark not in candles:
            raise ValueError(f"--benchmark {benchmark} must be one of --symbols ({', '.join(candles)})")
    first = next(iter(candles.values()))
    if len(first) - start_index < 2:
        raise ValueError("Need at least 2 bars to run a backtest")
    # Measured from the data: hourly crypto gives 24 bars a day and 8760 a year; daily
    # stock bars give 1 a day and ~252 a year (weekends and holidays are closed).
    # Measured over the scored bars only, so the warmup length can't change the scores.
    bars_per_day, bars_per_year = calendar([c.open_time for c in first[start_index:]])
    agents = daily_schedules([build_agent(spec, args) for spec in args.agents], args.agents, bars_per_day, args)
    for line in llm_budget_lines(agents):
        print(line)
    cost = CostModel(fee_bps=args.fee_bps, slippage_bps=args.slippage_bps)
    split_time = data.parse_date(args.split) if getattr(args, "split", None) else None
    financing = None
    if getattr(args, "margin_rate", None) is not None or getattr(args, "borrow_rate", None) is not None:
        from .replay import Financing

        rates = [r for r in (args.margin_rate, args.borrow_rate) if r is not None]
        if any(not (math.isfinite(r) and 0 <= r < 1) for r in rates):
            raise ValueError("--margin-rate and --borrow-rate must be yearly fractions between 0 and 1")
        financing = Financing(margin_rate=args.margin_rate if args.margin_rate is not None else 0.06,
                              borrow_rate=args.borrow_rate if args.borrow_rate is not None else 0.005)
    if split_time is not None and not first[start_index].open_time < split_time <= first[-1].open_time:
        raise ValueError("--split must fall inside the scored period (after its first bar, up to its last)")
    result = run_backtest(
        candles, agents,
        bars_per_year=bars_per_year,
        starting_cash=args.cash,
        cost=cost,
        benchmark=benchmark,
        start_index=start_index,
        listed=listed,
        min_history_bars=min_history_bars,
        split_time=split_time,
        funding=funding,
        financing=financing,
    )
    print(format_leaderboard(result))
    for r in result.agents:
        if r.extra.get("financing_paid"):
            print(f"financing: {r.name} paid {r.extra['financing_paid']:,.2f} in margin interest and borrow fees")
    paid = [(r.name, r.extra["funding_paid"]) for r in result.agents if r.extra.get("funding_paid")]
    if paid:
        print()
        for name, amount in paid:
            print(f"funding: {name} {'paid' if amount > 0 else 'received'} {abs(amount):,.2f} in total")
    if result.segments is not None:
        print()
        print(format_segments(result))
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


def daily_schedules(agents: list, specs: Sequence[str], bars_per_day: float, args) -> list:
    """Keep "decide once a day" true on any bar size.

    Weight strategies (rebalance_every) and the llm agent (decide_every) default to every 24
    bars, which is daily on hourly bars. On other bar sizes, e.g. daily stock bars, an agent
    whose spec doesn't set it explicitly is switched to once per day of bars.
    """
    per_day = max(1, round(bars_per_day))
    if per_day == 24:
        return agents
    out = []
    for spec, agent in zip(specs, agents):
        if isinstance(agent, LLMAgent) and "decide_every" not in spec:
            key, _, params = spec.partition(":")
            agent = build_agent(f"{key}:{params + ',' if params.strip() else ''}decide_every={per_day}", args)
        elif isinstance(agent, WeightStrategy) and "rebalance_every" not in spec:
            agent.policy.every = per_day
        elif isinstance(agent, (LeveragedStrategy, BasisTrade)) and "rebalance_every" not in spec:
            agent.rebalance_every = per_day
        out.append(agent)
    return out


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


def format_segments(result: BacktestResult) -> str:
    """In-sample vs out-of-sample: yearly growth, Sharpe and worst fall, ranked by out-of-sample Sharpe."""
    seg = result.segments

    def day(ms):
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")

    def cols(m):
        if m is None:
            return f"{'-':>8} {'-':>6} {'-':>7}"
        cagr = "-" if m.get("cagr") is None else f"{m['cagr'] * 100:+.1f}%"
        sharpe = "-" if m.get("sharpe") is None else f"{m['sharpe']:.2f}"
        return f"{cagr:>8} {sharpe:>6} {m['max_drawdown'] * 100:>6.1f}%"

    ins, out = seg["in_sample"], seg["out_of_sample"]
    title = (f"In-sample {day(ins['start_time'])} to {day(ins['end_time'])} | out-of-sample "
             f"{day(seg['split_time'])} to {day(out['end_time'])}" if ins and out else "Split")
    header = f"{'agent':<34} {'in: /yr':>8} {'sharpe':>6} {'max dd':>7}   {'out: /yr':>8} {'sharpe':>6} {'max dd':>7}"
    names = [r.name for r in result.agents]
    sharpe_out = {n: ((out or {}).get("agents", {}).get(n) or {}).get("sharpe") for n in names}
    ranked = sorted(names, key=lambda n: -(sharpe_out[n] if sharpe_out[n] is not None else -1e9))
    lines = [title, "", header, "-" * len(header)]
    for n in ranked:
        lines.append(f"{n[:34]:<34} {cols((ins or {}).get('agents', {}).get(n))}   "
                     f"{cols((out or {}).get('agents', {}).get(n))}")
    label = f"benchmark (hold {result.benchmark_symbol})" if result.benchmark_symbol else "benchmark (equal-weight)"
    lines.append("-" * len(header))
    lines.append(f"{label[:34]:<34} {cols((ins or {}).get('benchmark'))}   {cols((out or {}).get('benchmark'))}")
    return "\n".join(lines)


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
    bench_label = f"benchmark (hold {result.benchmark_symbol})" if result.benchmark_symbol else "benchmark (equal-weight hold)"
    lines.append("-" * len(header))
    lines.append(
        f"{'':>2}  {bench_label:<30} {pct(b.total_return):>9} {num(b.sharpe):>7} "
        f"{b.max_drawdown * 100:>7.2f}% {'':>6} {'':>9} {'':>6}"
    )
    return "\n".join(lines)
