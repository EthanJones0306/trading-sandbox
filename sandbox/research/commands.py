"""`python -m sandbox research ...`: run the news analyst once, on a schedule, or just score it."""
from __future__ import annotations

import signal
import threading
import time
from datetime import datetime, timezone
from typing import Callable

from sandbox.research import trial
from sandbox.research.journal import DAY_MS, append_entry, predictions, read_entries
from sandbox.research.score import update_scorecard

DEFAULT_COINS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT", "DOGEUSDT", "HYPEUSDT", "ADAUSDT",
                 "LINKUSDT", "SUIUSDT")
DEFAULT_QUERIES = ("Hyperliquid", "bitcoin ETF", "crypto regulation", "stablecoin")
DEFAULT_STOCKS = ("SPY", "QQQ", "NVDA", "AAPL", "MSFT", "TSLA", "COIN", "MSTR")
# Google News searches for stock news (free, no key): two on the market, then one per company.
MARKET_QUERIES = ("stock market today", "Federal Reserve interest rates")
STOCK_NAMES = {"NVDA": "Nvidia", "AAPL": "Apple", "MSFT": "Microsoft", "TSLA": "Tesla", "COIN": "Coinbase",
               "MSTR": "MicroStrategy", "AMZN": "Amazon", "GOOGL": "Alphabet", "META": "Meta", "AMD": "AMD"}
INDEX_FUNDS = frozenset({"SPY", "QQQ", "DIA", "IWM", "VTI", "VOO"})  # covered by the market searches


def stock_queries(stocks) -> list[str]:
    """The stock-news searches for these tickers."""
    if not stocks:
        return []
    return [*MARKET_QUERIES, *(f"{STOCK_NAMES.get(s, s)} stock" for s in stocks if s not in INDEX_FUNDS)]
CHECK_SECONDS = 300  # how often the schedule re-checks the clock (see run_forever)
RETRY_FAILED_MS = 30 * 60_000  # after a run whose analyst failed, try again this soon, not a full period later


def _caller(args):
    from sandbox.cli import llm_fallbacks
    from sandbox.llm import make_caller

    extra = {} if args.llm_provider == "anthropic" else {"json_mode": "schema"}
    return make_caller(args.llm_provider, model=args.llm_model, effort=args.llm_effort, max_tokens=4000,
                       use_fallbacks=False, cache_dir=None, fallback_providers=llm_fallbacks(args), **extra)


def run_once(args, log: Callable[[str], None] = print, collect=None, caller=None,
             clock: Callable[[], int] | None = None, shadow_caller=None) -> dict:
    """Collect sources, ask the analyst, append to the journal, update the scorecard. Returns the entry.

    `clock` gives the time in ms (default: the wall clock); it stamps `now` and `written`.
    With `--shadow-provider` set, the Claude shadow trial (trial.py) then answers the same briefing
    into its own journal; nothing it does can change or delay the baseline entry.
    """
    clock = clock or (lambda: int(time.time() * 1000))
    from sandbox.news.sources import collect as default_collect
    from sandbox.research.analyst import analyze

    stocks = [s.upper() for s in getattr(args, "stocks", None) or []]
    coins = [c.upper() for c in args.coins] + stocks
    now = clock()
    open_preds = [p for p in predictions(read_entries(args.journal)) if p["made"] <= now < p["expires"]]
    snap = (collect or default_collect)(symbols=[c for c in coins if c not in stocks], queries=args.queries,
                                        hours=args.hours, log=log,
                                        **({"stocks": stocks, "stock_queries": stock_queries(stocks)} if stocks else {}))
    entry = analyze(snap, caller or _caller(args), tradable=coins, open_predictions=open_preds)
    # Stamped as it is written: the news trader may only act on it from now (see journal.py).
    entry = {**entry, "written": clock()}
    append_entry(args.journal, entry)
    stamp = datetime.fromtimestamp(entry["time"] / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    if entry.get("error"):
        log(f"research {stamp}: analyst failed ({entry['error']})")
    else:
        log(f"research {stamp}: {entry['regime']}; {len(entry['predictions'])} prediction(s) from "
            f"{len(snap.get('headlines', []))} headlines ({entry.get('model')})")
        for p in entry["predictions"]:
            log(f"  {p['direction']} {p['asset']} conviction {p['conviction']}, {p['horizon_days']}d: {p['catalyst'][:120]}")
    if snap.get("errors"):
        log(f"  sources that failed: {', '.join(snap['errors'])}")
    shadow = None
    if getattr(args, "shadow_provider", None):
        try:
            shadow = trial.run_shadow(args, snap, tradable=coins, baseline=entry, caller=shadow_caller,
                                      clock=clock, now=now, log=log)
        except Exception as e:  # a bug or outage in the trial must never cost the baseline its run
            log(f"  shadow trial failed: {type(e).__name__}: {e}")
    try:
        card = update_scorecard(read_entries(args.journal), args.scorecard)
        o = card["overall"]
        if o["n"]:
            log(f"  scorecard: {o['n']} graded, hit rate {o['hit_rate']:.0%}, average {o['avg_result'] * 100:+.2f}%")
    except Exception as e:  # scoring needs prices; never lose the run over it
        log(f"  scorecard not updated: {type(e).__name__}: {e}")
    if shadow is not None:
        try:
            trial.update_reports(args, log)
        except Exception as e:
            log(f"  trial report not updated: {type(e).__name__}: {e}")
    return entry


def cmd(args) -> int:
    if args.research_command == "once":
        entry = run_once(args)
        return 1 if entry.get("error") else 0
    if args.research_command == "score":
        card = update_scorecard(read_entries(args.journal), args.scorecard)
        o = card["overall"]
        print(f"{card['predictions']} predictions from {card['runs']} runs; {o['n']} graded"
              + (f", hit rate {o['hit_rate']:.0%}, average {o['avg_result'] * 100:+.2f}%" if o["n"] else ""))
        for bucket, s in card["by_conviction"].items():
            if s["n"]:
                print(f"  conviction {bucket}: {s['n']} graded, hit rate {s['hit_rate']:.0%}, "
                      f"average {s['avg_result'] * 100:+.2f}%")
        return 0
    if args.research_command == "compare":
        if trial.update_reports(args) is None:
            print(f"no shadow runs yet in {args.shadow_journal}")
        return 0
    return run_forever(args)


def run_forever(args, log: Callable[[str], None] = print) -> int:
    """Run every `--every-hours` (counting from the last journal entry), until SIGTERM or Ctrl-C."""
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    every = args.every_hours * 3_600_000
    stocks = getattr(args, "stocks", None) or []
    log(f"research: every {args.every_hours:g}h on {', '.join(args.coins)}"
        + (f" and stocks {', '.join(stocks)}" if stocks else "") + f"; journal {args.journal}")
    while not stop.is_set():
        entries = read_entries(args.journal)
        # A failed run (analyst error) is retried soon: waiting a full period would leave the
        # news trader without fresh calls for hours after a short provider outage.
        last = entries[-1] if entries else None
        due = 0 if last is None else last["time"] + (min(every, RETRY_FAILED_MS) if last.get("error") else every)
        wait = (due - int(time.time() * 1000)) / 1000
        if wait > 0:
            # Re-check the wall clock at least every 5 minutes: on a laptop the machine (and
            # Docker) sleeps, and a long wait would only count awake time, running late on wake.
            stop.wait(min(wait, CHECK_SECONDS))
            continue
        try:
            run_once(args, log)
        except Exception as e:  # keep the loop alive; try again later
            log(f"research: run failed ({type(e).__name__}: {e}); retrying in 30 minutes")
            stop.wait(1800)
    log("research: stopped")
    return 0


def add_parser(sub) -> None:
    from sandbox.llm import PROVIDERS

    research = sub.add_parser("research", help="News research analyst: predictions, journal and scorecard")
    cmds = research.add_subparsers(required=True, metavar="research_command", dest="research_command")
    for name, text in (("once", "collect news and market data, ask the analyst once, update the scorecard"),
                       ("run", "run every few hours until stopped (the Docker `research` service)"),
                       ("score", "grade the journal's predictions and print the scorecard"),
                       ("compare", "grade the Claude shadow trial against the baseline (docs/claude-trial.md)")):
        p = cmds.add_parser(name, help=text)
        p.add_argument("--journal", default="data/research/journal.jsonl")
        p.add_argument("--scorecard", default="results/research-scorecard.json")
        if name != "score":
            p.add_argument("--shadow-journal", default="data/research/shadow-journal.jsonl")
            p.add_argument("--shadow-scorecard", default="results/research-shadow-scorecard.json")
            p.add_argument("--trial-report", default="results/research-trial.json")
        if name in ("score", "compare"):
            continue
        p.add_argument("--coins", nargs="+", default=list(DEFAULT_COINS), help="Binance USDT symbols it may predict")
        p.add_argument("--queries", nargs="*", default=list(DEFAULT_QUERIES), help="Google News searches")
        p.add_argument("--stocks", nargs="*", default=list(DEFAULT_STOCKS),
                       help="US stock/ETF tickers it may also predict (Tiingo; one request each per run)")
        p.add_argument("--hours", type=float, default=24, help="headline window in hours (default 24)")
        p.add_argument("--llm-provider", default="groq", choices=["anthropic", *PROVIDERS])
        p.add_argument("--llm-model", default=None)
        p.add_argument("--llm-fallback", nargs="*", default=["mistral"], metavar="PROVIDER[=MODEL]")
        p.add_argument("--llm-effort", default="low", choices=["low", "medium", "high", "xhigh", "max"])
        p.add_argument("--shadow-provider", default=None, choices=["anthropic", *PROVIDERS],
                       help="run the shadow trial: this provider answers the same briefing into --shadow-journal "
                            "(off by default; skipped while its API key is missing)")
        p.add_argument("--shadow-model", default=None, help="default: claude-opus-5-5 for anthropic")
        p.add_argument("--shadow-effort", default="medium", choices=["low", "medium", "high", "xhigh", "max"])
        if name == "run":
            p.add_argument("--every-hours", type=float, default=6.0)
    research.set_defaults(handler=cmd)


__all__ = ["DAY_MS", "add_parser", "cmd", "run_once", "run_forever"]
