"""The runner loop: keep every live session up to date as bars close."""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable, Sequence

from sandbox import data

from .config import config_path, list_names, load_config
from .session import GRACE_MS, Fetch, LiveSession, now_ms

RESCAN_SECONDS = 300.0
HINT = ("No live sessions in {dir} yet. Create one with: python -m sandbox live start NAME "
        "--symbols BTCUSDT ETHUSDT --agents buy_and_hold sma_trend")


def run_forever(
    names: Sequence[str] | None,
    *,
    store: data.CandleStore,
    live_dir: str | Path = "data/live",
    results_dir: str | Path = "results",
    poll_seconds: float = 30.0,
    once: bool = False,
    fetch: Fetch = data.fetch_klines,
    clock: Callable[[], int] = now_ms,
    stop: threading.Event | None = None,
    wait: Callable[[float], object] | None = None,
    log: Callable[[str], None] = print,
    rescan_seconds: float = RESCAN_SECONDS,
) -> int:
    """Run the named sessions (None: every session in `live_dir`) until `stop` is set; return 0.

    Loading a session replays it up to the latest closed bar. Then each session is polled once its
    next bar is due (plus a grace period), and polled again every `poll_seconds` while that bar is
    missing or a fetch fails. Before each poll the session's config file is checked: if it changed
    or is gone, the session is reloaded or stopped first, so results always match the config on
    disk. Every `rescan_seconds` the directory is re-read to start new sessions. With `once`, load
    (catch up) and return. `wait(seconds)` sleeps (default: `stop.wait`, so a stop wakes it at once).
    """
    stop = stop or threading.Event()
    wait = wait or stop.wait
    loaded = _Sessions(store=store, live_dir=live_dir, results_dir=results_dir, fetch=fetch, clock=clock, log=log)
    hinted, next_scan = False, None
    while not stop.is_set():
        if next_scan is None or clock() >= next_scan:
            wanted = list_names(live_dir) if names is None else list(names)
            for name in sorted(set(wanted) | set(loaded.sessions)):
                if stop.is_set():
                    break
                loaded.refresh(name, start=name in wanted)
            next_scan = clock() + int(rescan_seconds * 1000)
        if not loaded.sessions and not hinted:
            log(HINT.format(dir=live_dir) + ("" if once else "  (checking again every few minutes)"))
        hinted = not loaded.sessions
        if once:
            break
        for name in sorted(loaded.sessions):
            if stop.is_set():
                break
            due = loaded.sessions[name][0].next_bar_due + GRACE_MS
            if clock() >= due and loaded.refresh(name, start=False):
                try:
                    loaded.sessions[name][0].poll()
                except Exception as e:  # e.g. a results write failed: report it, keep the others running
                    log(f"{name}: error: {type(e).__name__}: {e}")
        now = clock()
        dues = [s.next_bar_due + GRACE_MS - now for s, _ in loaded.sessions.values()]
        delays = [int(poll_seconds * 1000), next_scan - now, *(d for d in dues if d > 0)]
        if not stop.is_set():
            wait(max(min(delays), 0) / 1000)
    return 0


class _Sessions:
    """Loaded sessions, each with the modification time of the config file it was built from."""

    def __init__(self, *, store, live_dir, results_dir, fetch, clock, log):
        self.sessions: dict[str, tuple[LiveSession, int]] = {}
        self._problems: dict[str, str] = {}  # last load error per name, so each is printed once
        self._store, self._live_dir, self._results_dir = store, live_dir, results_dir
        self._fetch, self._clock, self._log = fetch, clock, log

    def refresh(self, name: str, start: bool) -> bool:
        """Make the loaded session match its config file; return whether one is loaded now.

        A changed file reloads the session; a missing or broken one stops it. With `start`, a
        session that isn't loaded yet is loaded.
        """
        current = self.sessions.get(name)
        if current is None and not start:
            return False
        try:
            mtime = config_path(self._live_dir, name).stat().st_mtime_ns
        except (OSError, ValueError):  # missing file, or not a valid session name
            mtime = None
        if current is not None and current[1] == mtime:
            return True
        if current is not None and mtime is None:
            del self.sessions[name]
            self._log(f"{name}: config removed; stopped")
            return False
        try:
            config = load_config(self._live_dir, name)
            if current is not None and current[0].config == config:
                self.sessions[name] = (current[0], mtime)  # touched, not changed
                return True
            session = LiveSession(config, self._store, results_dir=self._results_dir, fetch=self._fetch,
                                  clock=self._clock, log=self._log)
        except Exception as e:  # a bad config or agent spec must not stop the other sessions
            message = f"{type(e).__name__}: {e}"
            if current is not None:
                del self.sessions[name]
                self._log(f"{name}: stopped: cannot load the changed config ({message})")
            elif self._problems.get(name) != message:
                self._log(f"{name}: cannot load ({message})")
            self._problems[name] = message
            return False
        self.sessions[name] = (session, mtime)
        self._problems.pop(name, None)
        return True
