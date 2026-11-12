"""`python -m sandbox polymarket ...`: scan, paper-bet, settle, backtest, or run on a schedule."""
from __future__ import annotations

import json
import signal
import threading
import time
from datetime import date, datetime, timedelta, timezone

from sandbox.polymarket.book import DEFAULT_LEDGER, DEFAULT_SCORECARD, is_daily, place, scan, scorecard, settle
from sandbox.polymarket.markets import Client

DEFAULT_BACKTEST = "results/polymarket-backtest.json"
CHECK_SECONDS = 300  # how often the schedule re-checks the clock (see run_forever)


def _client(args) -> Client:
    return Client(cache_dir=args.cache)


def _scan(args) -> list[dict]:
    return scan(_client(args), kinds=tuple(args.kinds), vol_days=args.vol_days, vol_mult=args.vol_mult,
                min_edge=args.min_edge, stake=args.stake)


def cycle(args, log=print) -> dict:
    """One round: scan, place paper bets, settle what resolved, write the scorecard."""
    client = _client(args)
    rows = _scan(args)
    place(rows, args.ledger, daily_only=not args.all_markets, log=log)
    settle(client, args.ledger, log=log)
    card = scorecard(args.ledger, args.scorecard, scan_rows=rows, backtest=args.backtest)
    p = card["paper"]
    log(f"polymarket: {len(rows)} markets scanned; {p['bets']} paper bets ({p['open']} open), "
        f"settled P&L ${p['pnl']:,.2f}" + (f" ({p['roi'] * 100:+.1f}%)" if p["roi"] is not None else ""))
    return card


def cmd(args) -> int:
    if args.pm_command == "scan":
        for r in _scan(args)[:args.top]:
            m, b = r["market"], r["bet"]
            tag = "daily" if is_daily(m) else "long"
            offer = f"{b['side'].upper()} @ {b['price']:.3f}, expected {b['expected_return']:+.0%}" if b else "-"
            print(f"{m['question'][:58]:58} [{tag}] model {r['p_model']:6.1%} market {r['p_market']:6.1%}  {offer}")
        return 0
    if args.pm_command == "paper":
        cycle(args)
        return 0
    if args.pm_command == "settle":
        settle(_client(args), args.ledger)
        scorecard(args.ledger, args.scorecard, backtest=args.backtest)
        return 0
    if args.pm_command == "backtest":
        from sandbox.data import CandleStore, parse_date
        from sandbox.polymarket.backtest import Prices, run

        end = date.fromisoformat(args.end) if args.end else datetime.now(timezone.utc).date() - timedelta(days=2)
        start = end - timedelta(days=args.days)
        with CandleStore(args.db) as store:
            bars = {s: store.load(s, "1h", parse_date(str(start - timedelta(days=30)))) for s in ("BTCUSDT", "ETHUSDT")}
        missing = [s for s, b in bars.items() if not b]
        if missing:
            raise ValueError(f"no hourly data for {', '.join(missing)} in {args.db}: download --interval 1h first")
        res = run(_client(args), Prices(bars), start, end, vol_mults=tuple(args.vol_mults), min_edge=args.min_edge,
                  half_spread=args.half_spread)
        with open(args.backtest, "w") as f:
            json.dump(res, f, allow_nan=False)
        scorecard(args.ledger, args.scorecard, backtest=args.backtest)
        print(f"written to {args.backtest}")
        return 0
    return run_forever(args)


def run_forever(args, log=print) -> int:
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    log(f"polymarket: paper betting every {args.every_minutes:g} minutes; ledger {args.ledger}")
    next_round = 0.0
    while not stop.is_set():
        now = time.time()
        if now < next_round:
            # Re-check the wall clock every few minutes: a laptop (and Docker) sleeps, and one long
            # wait would only count awake time, so rounds would run late after a wake.
            stop.wait(min(next_round - now, CHECK_SECONDS))
            continue
        next_round = now + args.every_minutes * 60
        try:
            cycle(args, log)
        except Exception as e:  # network trouble: try again next round
            log(f"polymarket: round failed ({type(e).__name__}: {e})")
    log("polymarket: stopped")
    return 0


def add_parser(sub) -> None:
    pm = sub.add_parser("polymarket", help="Polymarket crypto price markets: model, backtest and paper bets")
    cmds = pm.add_subparsers(required=True, metavar="pm_command", dest="pm_command")
    for name, text in (("scan", "show open markets: model vs market, and any bet worth placing"),
                       ("paper", "one round: scan, place paper bets, settle, update the scorecard"),
                       ("settle", "settle resolved paper bets and update the scorecard"),
                       ("backtest", "score the model against the market on resolved daily markets"),
                       ("run", "paper-bet every hour until stopped (the Docker `polymarket` service)")):
        p = cmds.add_parser(name, help=text)
        p.add_argument("--ledger", default=DEFAULT_LEDGER)
        p.add_argument("--scorecard", default=DEFAULT_SCORECARD)
        p.add_argument("--backtest", default=DEFAULT_BACKTEST)
        p.add_argument("--cache", default="data/polymarket/cache")
        p.add_argument("--min-edge", type=float, default=0.05, help="bet when expected return per $ >= this")
        if name in ("scan", "paper", "run"):
            p.add_argument("--kinds", nargs="+", default=["hit"], choices=["hit", "above"],
                           help="market kinds to bet on (default hit: the backtest's winner)")
            p.add_argument("--vol-days", type=float, default=7)
            p.add_argument("--vol-mult", type=float, default=1.0)
            p.add_argument("--stake", type=float, default=100.0, help="paper dollars per bet")
            p.add_argument("--all-markets", action="store_true", help="also bet on month- and year-long markets")
        if name == "scan":
            p.add_argument("--top", type=int, default=25)
        if name == "run":
            p.add_argument("--every-minutes", type=float, default=60)
        if name == "backtest":
            p.add_argument("--days", type=int, default=180)
            p.add_argument("--end", default=None, help="last ET day, YYYY-MM-DD (default: 2 days ago)")
            p.add_argument("--db", default="data/market.db")
            p.add_argument("--vol-mults", nargs="+", type=float, default=[0.9, 1.0, 1.15, 1.3])
            p.add_argument("--half-spread", type=float, default=0.01)
    pm.set_defaults(handler=cmd)
