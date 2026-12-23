"""Local dashboard server: `python -m sandbox serve`.

Serves the built dashboard (frontend/dist) and a small read-only JSON API over the
results files in `results/`:

  GET /api/runs                         every run, newest first, with headline numbers
  GET /api/runs/<id>                    one run: metrics, downsampled curves, agent extras
  GET /api/runs/<id>/agents/<n>         one agent in detail: fills (paged), rejections, errors
  GET /api/explain?spec=<agent spec>    a plain-English overview of a strategy spec
  GET /api/research?analyst=<who>       a research analyst's scorecard: free (default) or claude, the
                                        shadow trial (research-scorecard.json, research-shadow-scorecard.json)
  GET /api/polymarket                   Polymarket paper bets and backtest (polymarket-scorecard.json)
  GET /api/mytrades                     your own paper trades, open ones marked to live prices
  POST /api/mytrades                    log one: {"action": "open", "symbol", "side", "amount", "note",
                                        "stop", "target"} or {"action": "close", "id", "note"}

The only write is POST /api/mytrades, which appends to your paper-trade ledger. It accepts JSON
from the dashboard itself only (same origin), up to 10 kB.
                                        query: offset (default 0), limit (default 200, max 1000)

Results files hold every hourly equity point and every fill (often 10-20 MB), so the
API sends curves downsampled to a few thousand points, keeping each bucket's highest
and lowest values so drawdowns stay visible. Binds to 127.0.0.1 by default.
"""
from __future__ import annotations

import gzip
import json
import math
import mimetypes
import re
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import parse_qs, unquote, urlparse

from sandbox.names import agent_label, run_title

RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
SUMMARY_POINTS = 1500  # per curve in a run summary
DETAIL_POINTS = 4000  # for a single agent's curve
DIST_DIR = Path(__file__).resolve().parent.parent / "frontend" / "dist"


class NotFound(Exception):
    pass


class BadRequest(Exception):
    pass


def downsample(curve: Sequence[Sequence[float]], max_points: int) -> list[list[float]]:
    """At most ~max_points of a [time, value] curve: per bucket, its low and high in time order.

    The first and last points are always kept, so start and end values are exact.
    """
    n = len(curve)
    if n <= max_points:
        return [list(p) for p in curve]
    buckets = max(1, max_points // 2 - 1)
    size = math.ceil(n / buckets)
    out = [list(curve[0])]
    for start in range(0, n, size):
        chunk = curve[start:start + size]
        lo = min(range(len(chunk)), key=lambda i: chunk[i][1])
        hi = max(range(len(chunk)), key=lambda i: chunk[i][1])
        for i in sorted({lo, hi}):
            point = list(chunk[i])
            if point[0] > out[-1][0]:
                out.append(point)
    if out[-1][0] != curve[-1][0]:
        out.append(list(curve[-1]))
    return out


def agent_kind(extra: dict) -> str:
    """'swarm', 'llm' or 'strategy', from what the agent reported."""
    if "allocations" in extra and "reports" in extra:
        return "swarm"
    if "api_calls" in extra:
        return "llm"
    return "strategy"


class ResultsStore:
    """Reads results files from one directory, caching each by modification time and size."""

    def __init__(self, directory: str | Path):
        self.directory = Path(directory).resolve()
        self._cache: dict[str, tuple[float, int, dict]] = {}
        self._lock = threading.Lock()

    def _path(self, run_id: str) -> Path:
        if not RUN_ID.match(run_id):
            raise NotFound(f"no run {run_id!r}")
        path = (self.directory / f"{run_id}.json").resolve()
        if path.parent != self.directory or not path.is_file():
            raise NotFound(f"no run {run_id!r}")
        return path

    def _scorecard(self, name: str, key: str, hint: str) -> dict:
        path = self.directory / name
        try:
            data = json.loads(path.read_text())
        except FileNotFoundError:
            raise NotFound(f"no {name} yet: run `{hint}`") from None
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as e:
            raise BadRequest(f"{name} is not readable: {e}") from None
        if not isinstance(data, dict) or not isinstance(data.get(key), list):
            raise BadRequest(f"{name} is not in the expected format")
        return data

    def research(self, analyst: str = "free") -> dict:
        """The research scorecard written by `python -m sandbox research`, or NotFound if there is none.

        `analyst` is "free" (the baseline the news traders use) or "claude" (the shadow trial).
        """
        if analyst == "free":
            return self._scorecard("research-scorecard.json", "rows", "python -m sandbox research once")
        if analyst == "claude":
            return self._scorecard("research-shadow-scorecard.json", "rows",
                                   "python -m sandbox research once --shadow-provider anthropic")
        raise BadRequest("analyst must be free or claude")

    def polymarket(self) -> dict:
        """The Polymarket scorecard written by `python -m sandbox polymarket`, or NotFound."""
        return self._scorecard("polymarket-scorecard.json", "bets", "python -m sandbox polymarket paper")

    def load(self, run_id: str) -> dict:
        path = self._path(run_id)
        stat = path.stat()
        with self._lock:
            cached = self._cache.get(run_id)
            if cached and cached[0] == stat.st_mtime and cached[1] == stat.st_size:
                return cached[2]
        try:
            data = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as e:
            raise BadRequest(f"run {run_id!r} is not a readable results file: {e}") from None
        if not isinstance(data, dict) or not isinstance(data.get("agents"), list):
            raise BadRequest(f"run {run_id!r} is not a results file")
        with self._lock:
            self._cache[run_id] = (stat.st_mtime, stat.st_size, data)
        return data

    def list_runs(self) -> list[dict]:
        runs = []
        if not self.directory.is_dir():
            return runs
        files = sorted(self.directory.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for path in files:
            run_id = path.stem
            if not RUN_ID.match(run_id):
                continue
            try:
                runs.append(self._header(run_id, self.load(run_id)))
            except (NotFound, BadRequest):
                continue  # not a results file; skip it rather than break the list
        return runs

    def _header(self, run_id: str, data: dict) -> dict:
        path = self._path(run_id)
        agents = data["agents"]
        # An agent that never traded still holds its starting cash, so in a falling market it would "win"
        # by doing nothing. Rank only agents that traded, unless none has yet.
        traded = [a for a in agents if ((a.get("metrics") or {}).get("n_trades") or 0) > 0]
        best = max(traded or agents, key=lambda a: (a.get("metrics") or {}).get("final_equity") or 0, default=None)
        title, description = run_title(run_id)
        return {
            "id": run_id,
            "title": title,  # plain-English names (sandbox/names.py) beside the recorded ones
            "description": description,
            "file_size": path.stat().st_size,
            "modified": datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "symbols": data.get("symbols"),
            "start_time": data.get("start_time"),
            "end_time": data.get("end_time"),
            "n_bars": data.get("n_bars"),
            "starting_cash": data.get("starting_cash"),
            "cost": data.get("cost"),
            "run": data.get("run"),
            "live": data.get("live"),  # status block of a live session (None for backtests)
            "n_agents": len(agents),
            "benchmark_return": (data.get("benchmark") or {}).get("total_return"),
            "benchmark_symbol": data.get("benchmark_symbol"),  # None = equal-weight hold of all symbols
            "best": {"name": best["name"], "label": agent_label(best["name"]),
                     "total_return": best["metrics"].get("total_return"),
                     "n_trades": best["metrics"].get("n_trades")} if best else None,
        }

    def summary(self, run_id: str) -> dict:
        data = self.load(run_id)
        bench_curve = data.get("benchmark_curve")
        return {
            **self._header(run_id, data),
            "benchmark": data.get("benchmark"),
            "benchmark_curve": downsample(bench_curve, SUMMARY_POINTS) if bench_curve else None,
            "segments": data.get("segments"),  # in-sample / out-of-sample metrics when the run had --split
            "agents": [
                {
                    "index": i,
                    "name": a["name"],
                    "label": agent_label(a["name"]),
                    "kind": agent_kind(a.get("extra") or {}),
                    "metrics": a["metrics"],
                    "equity_curve": downsample(a.get("equity_curve") or [], SUMMARY_POINTS),
                    "n_fills": len(a.get("fills") or []),
                    "n_rejections": len(a.get("rejections") or []),
                    "n_errors": len(a.get("errors") or []),
                    "extra": a.get("extra") or {},
                }
                for i, a in enumerate(data["agents"])
            ],
        }

    def agent(self, run_id: str, index: int, offset: int = 0, limit: int = 200) -> dict:
        data = self.load(run_id)
        if not 0 <= index < len(data["agents"]):
            raise NotFound(f"run {run_id!r} has no agent {index}")
        if offset < 0 or not 1 <= limit <= 1000:
            raise BadRequest("offset must be >= 0 and limit between 1 and 1000")
        a = data["agents"][index]
        fills = a.get("fills") or []
        return {
            "index": index,
            "name": a["name"],
            "label": agent_label(a["name"]),
            "specialist_labels": specialist_labels(a.get("extra") or {}),
            "kind": agent_kind(a.get("extra") or {}),
            "metrics": a["metrics"],
            "equity_curve": downsample(a.get("equity_curve") or [], DETAIL_POINTS),
            "fills": fills[offset:offset + limit],
            "fills_total": len(fills),
            "offset": offset,
            "limit": limit,
            "rejections": (a.get("rejections") or [])[:500],
            "rejections_total": len(a.get("rejections") or []),
            "errors": a.get("errors") or [],
            "extra": a.get("extra") or {},
        }


def specialist_labels(extra: dict) -> dict[str, str]:
    """Plain names for every specialist a swarm mentions (empty for other agents)."""
    names = {r["name"] for r in extra.get("reports") or [] if r.get("name")}
    for a in extra.get("allocations") or []:
        names.update(a.get("allocation") or {})
    for d in (extra.get("allocator") or {}).get("decisions") or []:
        names.update(d.get("requested") or {}, d.get("allocation") or {})
    return {n: agent_label(n) for n in sorted(names)}


def cached_prices(price_of, ttl: float = 30.0, stock_ttl: float | None = None, many=None):
    """`price_of` with quotes reused for a while: `ttl` seconds for crypto, `stock_ttl` (default
    10 x ttl) for stocks, since Tiingo's free plan allows 50 requests an hour. `many(symbols)`, if
    given, fetches several at once and is exposed as `.many` for batch callers."""
    cache: dict[str, tuple[float, dict]] = {}
    lock = threading.Lock()
    stock_ttl = ttl * 10 if stock_ttl is None else stock_ttl

    def fresh(symbol: str) -> dict | None:
        hit = cache.get(symbol)
        limit = ttl if symbol.endswith("USDT") else stock_ttl
        return hit[1] if hit and time.time() - hit[0] < limit else None

    def get(symbol: str) -> dict:
        with lock:
            hit = fresh(symbol)
        if hit is not None:
            return hit
        quote = price_of(symbol)
        with lock:
            cache[symbol] = (time.time(), quote)
        return quote

    def get_many(symbols) -> dict[str, dict]:
        with lock:
            out = {s: q for s in symbols if (q := fresh(s)) is not None}
        missing = [s for s in symbols if s not in out]
        if missing:
            quotes = many(missing) if many is not None else {s: price_of(s) for s in missing}
            with lock:
                for s, q in quotes.items():
                    cache[s] = (time.time(), q)
            out.update(quotes)
        return out

    get.many = get_many
    return get


def make_handler(store: ResultsStore, dist_dir: Path = DIST_DIR, manual_ledger: str | Path | None = None,
                 price_of=None, price_ttl: float = 30.0):
    dist_dir = dist_dir.resolve()
    from sandbox.manual import trades as manual

    manual_ledger = manual_ledger or manual.DEFAULT_LEDGER
    quotes = cached_prices(price_of or manual.live_price, price_ttl,
                           many=None if price_of is not None else manual.live_prices)

    class Handler(BaseHTTPRequestHandler):
        server_version = "SandboxDashboard/1"

        def log_message(self, format, *args):  # keep the terminal quiet
            pass

        def do_GET(self):
            url = urlparse(self.path)
            path = unquote(url.path)
            try:
                if path == "/api/runs":
                    return self._json(store.list_runs())
                if path == "/api/research":
                    return self._json(store.research(parse_qs(url.query).get("analyst", ["free"])[0]))
                if path == "/api/polymarket":
                    return self._json(store.polymarket())
                if path == "/api/mytrades":
                    return self._json(manual.book(manual_ledger, price_of=quotes))
                if path == "/api/explain":
                    from sandbox.agents.catalog import explain

                    spec = parse_qs(url.query).get("spec", [""])[0]
                    if not spec or len(spec) > 300:
                        raise BadRequest("spec is required (at most 300 characters)")
                    try:
                        return self._json(explain(spec))
                    except ValueError as e:
                        raise BadRequest(str(e)) from None
                parts = path.strip("/").split("/")
                if parts[:2] == ["api", "runs"] and len(parts) == 3:
                    return self._json(store.summary(parts[2]))
                if parts[:2] == ["api", "runs"] and len(parts) == 5 and parts[3] == "agents":
                    query = parse_qs(url.query)
                    try:
                        index = int(parts[4])
                        offset = int(query.get("offset", ["0"])[0])
                        limit = int(query.get("limit", ["200"])[0])
                    except ValueError:
                        raise BadRequest("agent index, offset and limit must be integers") from None
                    return self._json(store.agent(parts[2], index, offset, limit))
                if path.startswith("/api/"):
                    raise NotFound(f"no API route {path}")
                return self._static(path)
            except NotFound as e:
                return self._json({"error": str(e)}, status=404)
            except BadRequest as e:
                return self._json({"error": str(e)}, status=400)

        def do_POST(self):
            path = unquote(urlparse(self.path).path)
            if path != "/api/mytrades":
                return self._json({"error": f"no API route {path}"}, status=404)
            # Only the dashboard itself may write: same-origin JSON, small bodies.
            origin = self.headers.get("Origin")
            host = self.headers.get("Host", "")
            if origin and origin not in (f"http://{host}", f"https://{host}"):
                return self._json({"error": "cross-origin requests are not allowed"}, status=403)
            if self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
                return self._json({"error": "cross-site requests are not allowed"}, status=403)
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return self._json({"error": "send JSON"}, status=415)
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if not 0 < length <= 10_000:
                return self._json({"error": "body must be 1 byte to 10 kB"}, status=413)
            try:
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self._json({"error": "body is not a JSON object"}, status=400)
            try:
                if body.get("action") == "open":
                    record = manual.open_trade(manual_ledger, symbol=body.get("symbol", ""), side=body.get("side", ""),
                                               amount=body.get("amount"), note=body.get("note", ""),
                                               stop=body.get("stop"), target=body.get("target"), price_of=quotes)
                elif body.get("action") == "close":
                    record = manual.close_trade(manual_ledger, str(body.get("id", "")), note=body.get("note", ""),
                                                price_of=quotes)
                else:
                    return self._json({"error": 'action must be "open" or "close"'}, status=400)
            except manual.TradeError as e:
                return self._json({"error": str(e)}, status=400)
            except Exception as e:  # e.g. the price service is down
                return self._json({"error": f"could not get a live price ({type(e).__name__})"}, status=502)
            return self._json(record, status=201)

        def _json(self, payload: Any, status: int = 200):
            body = json.dumps(payload, allow_nan=False).encode()
            gzipped = "gzip" in self.headers.get("Accept-Encoding", "") and len(body) > 1024
            if gzipped:
                body = gzip.compress(body, compresslevel=5)
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            if gzipped:
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _static(self, path: str):
            index = dist_dir / "index.html"
            if not index.is_file():
                body = (b"<h1>Dashboard not built</h1><p>Run: <code>cd frontend &amp;&amp; npm install "
                        b"&amp;&amp; npm run build</code>, then restart <code>python -m sandbox serve</code>.</p>")
                return self._send(200, "text/html; charset=utf-8", body)
            target = (dist_dir / path.lstrip("/")).resolve()
            inside = target == dist_dir or dist_dir in target.parents
            if not inside or not target.is_file():
                target = index  # single-page app: unknown paths load the app
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            return self._send(200, ctype, target.read_bytes())

        def _send(self, status: int, ctype: str, body: bytes):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Handler


def make_server(results_dir: str | Path, host: str = "127.0.0.1", port: int = 8765,
                dist_dir: Path = DIST_DIR, manual_ledger: str | Path | None = None,
                price_of=None, price_ttl: float = 30.0) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(ResultsStore(results_dir), dist_dir, manual_ledger, price_of,
                                                          price_ttl))
