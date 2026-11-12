"""`python -m sandbox live {start,run,list}` (the parser is in sandbox/cli.py)."""
from __future__ import annotations

import json
import math
import signal
import threading
from pathlib import Path

from sandbox import data
from sandbox.cli import llm_budget_lines, llm_fallbacks

from .config import config_path, default_llm, list_names, load_config, new_config, save_config, utc_text, \
    validate_name
from .runner import run_forever
from .session import LiveSession, check_agents, is_permanent, now_ms


def run(args) -> int:
    return {"start": _start, "run": _run, "list": _list}[args.live_command](args)


def _start(args) -> int:
    path = config_path(args.live_dir, validate_name(args.name))
    if path.exists() and not args.replace:
        raise ValueError(f"live session {args.name!r} already exists ({path}); pass --replace to overwrite it")
    llm = {**default_llm(args.llm_provider, args.llm_model), "effort": args.llm_effort,
           "base_url": args.llm_base_url, "json_mode": args.llm_json, "cache": args.llm_cache}
    fallbacks = llm_fallbacks(args)
    if fallbacks:
        llm["fallbacks"] = [list(f) for f in fallbacks]
    config = new_config(
        args.name, symbols=args.symbols, interval=args.interval or ("1d" if args.source == "tiingo" else "1h"),
        agents=args.agents, now_ms=now_ms(), source=args.source,
        swarm_specialists=args.swarm_specialists, cash=args.cash, fee_bps=args.fee_bps,
        slippage_bps=args.slippage_bps, warmup_days=args.warmup_days, llm=llm,
    )
    agents = check_agents(config)
    with data.CandleStore(args.db) as store:  # download history before saving, so a bad symbol saves nothing
        session = LiveSession(config, store, results_dir=args.results, fetch=data.fetch_klines, clock=now_ms,
                              log=lambda line: None, write=False)
    if is_permanent(session.error):
        where = "Tiingo" if config.source == "tiingo" else "Binance"
        raise ValueError(f"cannot download {', '.join(config.symbols)} from {where}: {session.message}")
    save_config(config, args.live_dir, replace=args.replace)
    session.write()
    history = session.sim.n_bars
    step_ms = data.interval_ms(config.interval)
    print(f"\nLive session {config.name!r} saved to {path}")
    print(f"  {', '.join(config.symbols)} on {config.interval} bars; ${config.cash:,.2f} per agent, "
          f"fees {config.fee_bps:g}bps, slippage {config.slippage_bps:g}bps")
    print(f"  agents: {', '.join(a.name for a in agents)}")
    for line in llm_budget_lines(agents):
        print(f"  {line}")
    print(f"  history: {history} bars ({config.warmup_days:g} days before go-live) for the agents to look back on")
    print(f"  trading starts with the bar opening {utc_text(config.started_at)} UTC: agents decide when it closes "
          f"({utc_text(config.started_at + step_ms)} UTC) and their orders fill at the next bar's open")
    print(f"  results: {session.results_path} (shown in the dashboard)")
    if session.status == "error":
        print(f"  warning: could not download all history yet ({session.message}); the runner keeps retrying "
              "and rebuilds the session once it has it")
    print("\nNothing trades until the runner is running:")
    print("  python -m sandbox live run --all      (or: docker compose up -d)")
    return 0


def _run(args) -> int:
    if args.all == bool(args.names):
        raise ValueError("name the sessions to run, or pass --all (not both)")
    if not (math.isfinite(args.poll_seconds) and args.poll_seconds > 0):
        raise ValueError("--poll-seconds must be > 0")
    for name in args.names:
        load_config(args.live_dir, validate_name(name))  # fail now, not inside the loop
    stop = threading.Event()
    restore = _handle_stop_signals(stop)
    try:
        with data.CandleStore(args.db) as store:
            return run_forever(
                None if args.all else args.names, store=store, live_dir=args.live_dir, results_dir=args.results,
                poll_seconds=args.poll_seconds, once=args.once, fetch=data.fetch_klines, clock=now_ms, stop=stop,
            )
    finally:
        restore()


def _handle_stop_signals(stop: threading.Event):
    """Make SIGTERM and SIGINT set `stop` (the runner finishes its current write, then exits 0)."""
    if threading.current_thread() is not threading.main_thread():
        return lambda: None
    previous = {sig: signal.signal(sig, lambda *_: stop.set()) for sig in (signal.SIGTERM, signal.SIGINT)}

    def restore():
        for sig, handler in previous.items():
            signal.signal(sig, handler)

    return restore


def _list(args) -> int:
    names = list_names(args.live_dir)
    if not names:
        print(f"No live sessions in {args.live_dir}. Create one with: python -m sandbox live start NAME "
              "--symbols BTCUSDT --agents buy_and_hold")
        return 0
    header = f"{'name':<20} {'status':<8} {'started (UTC)':<16} {'last bar (UTC)':<16} {'bars':>6}  best"
    print(header)
    print("-" * len(header))
    for name in names:
        try:
            started = utc_text(load_config(args.live_dir, name).started_at)
        except ValueError:
            started = "bad config"
        live, best = {}, "-"
        try:
            results = json.loads((Path(args.results) / f"live-{name}.json").read_text())
            live = results.get("live") or {}
            top = max(results.get("agents") or [], key=lambda a: a["metrics"]["final_equity"], default=None)
            if top is not None:
                ret = top["metrics"]["total_return"]
                best = top["name"] + ("" if ret is None else f" {ret * 100:+.2f}%")
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass  # no results yet, or unreadable: show what the config says
        last = live.get("last_bar_time")
        print(f"{name:<20} {live.get('status', '-'):<8} {started:<16} {utc_text(last) if last else '-':<16} "
              f"{live.get('bars_processed', 0):>6}  {best}")
    return 0
