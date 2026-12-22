"""The news trader: turns the research analyst's predictions into positions, with hard risk limits."""
from __future__ import annotations

import math
import os
from pathlib import Path

from sandbox.portfolio.base import Context
from sandbox.portfolio.leverage import LeveragedStrategy
from sandbox.research.journal import DAY_MS, DEFAULT_JOURNAL, predictions, read_entries



def clip(text: str, limit: int) -> str:
    """`text` cut to about `limit` characters at a word boundary, with an ellipsis if cut."""
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(",;:.") + "…"

class NewsTrader(LeveragedStrategy):
    """Trades the research journal's open predictions (see `python -m sandbox research`).

    Each prediction with conviction >= `min_conviction` on a coin this session trades gets
    `max_per_idea` x conviction/10 of the portfolio, long or short (shorts only with
    `allow_short` = 1), from the bar it was written until its horizon ends, or until the price
    moves `stop_loss` against it from the price it was made at (then it is dropped for good).
    The horizon and the stop both count from when the run started (`made`), not from when the call
    was written and traded (`visible`), so a slow run shortens the hold and shifts the stop.
    Ideas on the same coin add up, and the total is capped at `max_leverage`.

    Only predictions written before the end of the current bar are used, read from an
    append-only journal, so a live session replays exactly what it did. The journal path is
    data/research/journal.jsonl, or $SANDBOX_RESEARCH_JOURNAL. Keyword arguments go to
    LeveragedStrategy.
    """

    def __init__(self, max_per_idea: float = 0.3, min_conviction: int = 5, stop_loss: float = 0.08,
                 allow_short: int = 1, max_leverage: float = 1.0, rebalance_every: int = 1, min_trade: float = 0.05,
                 **kwargs):
        if not (math.isfinite(max_per_idea) and 0 < max_per_idea <= 2):
            raise ValueError(f"max_per_idea must be in (0, 2], got {max_per_idea!r}")
        if not (isinstance(min_conviction, int) and 1 <= min_conviction <= 10):
            raise ValueError(f"min_conviction must be an integer 1-10, got {min_conviction!r}")
        if not (math.isfinite(stop_loss) and 0 < stop_loss < 1):
            raise ValueError(f"stop_loss must be in (0, 1), got {stop_loss!r}")
        if allow_short not in (0, 1):
            raise ValueError(f"allow_short must be 0 or 1, got {allow_short!r}")
        super().__init__(max_leverage=max_leverage, rebalance_every=rebalance_every, min_trade=min_trade, **kwargs)
        self.max_per_idea = max_per_idea
        self.min_conviction = min_conviction
        self.stop_loss = stop_loss
        self.allow_short = allow_short
        self.journal_path = os.environ.get("SANDBOX_RESEARCH_JOURNAL", DEFAULT_JOURNAL)
        self.reset()

    @property
    def variant(self) -> str | None:
        """A word for the dashboard's title when this isn't the standard version."""
        return None if self.allow_short else "long only"

    def describe_rule(self) -> str:
        """What this instance does, in plain words, from its actual settings."""
        sizing = (f"Each call with conviction {self.min_conviction}/10 or more gets up to {self.max_per_idea:.0%} of the "
                  f"portfolio at 10/10 (scaled by conviction), until its horizon ends or the price moves "
                  f"{self.stop_loss:.0%} against it. Both count from when the analyst's run started, not from when "
                  f"the trade opened: a call written late is held for less time, and its stop is measured from the "
                  f"price the analyst saw. Total exposure is capped at {self.max_leverage:g}x the portfolio.")
        if self.allow_short:
            return f"Long and short: follows the analyst's calls in both directions. {sizing}"
        return (f"Long only: follows the analyst's long calls and ignores its short calls, holding cash instead. "
                f"{sizing} Run beside the standard version, it shows whether the analyst's edge comes from its "
                f"bullish calls or its bearish ones.")

    def reset(self) -> None:
        self._cache: tuple[tuple, list] | None = None
        self.stopped: set[str] = set()
        self.traded: set[str] = set()

    def _predictions(self) -> list[dict]:
        path = Path(self.journal_path)
        try:
            stat = path.stat()
            key = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            return []
        if self._cache is None or self._cache[0] != key:
            self._cache = (key, predictions(read_entries(path)))
        return self._cache[1]

    def target_exposures(self, ctx: Context) -> dict[str, float]:
        market = ctx.market
        now = market.time + round(DAY_MS / ctx.bars_per_day)  # the end of the bar just closed
        trading = set(market.symbols)
        tradable = self.tradable(market)
        out: dict[str, float] = {}
        used: list[str] = []
        stopped: list[str] = []
        for p in self._predictions():
            if p["visible"] > now or now >= p["expires"] or p["id"] in self.stopped:
                continue
            if p["conviction"] < self.min_conviction or p["asset"] not in trading:
                continue
            short = p["direction"] == "short"
            if short and not (self.allow_short and p["asset"] in tradable):
                continue
            price, made_at = market.price(p["asset"]), p.get("price")
            if made_at:
                move = price / made_at - 1
                if (move >= self.stop_loss) if short else (move <= -self.stop_loss):
                    self.stopped.add(p["id"])
                    stopped.append(f"{p['direction']} {p['asset'].removesuffix('USDT')}: the price moved {move:+.1%} "
                                   f"since the call, past the {self.stop_loss:.0%} stop")
                    continue
            size = self.max_per_idea * min(1.0, p["conviction"] / 10)
            out[p["asset"]] = out.get(p["asset"], 0.0) + (-size if short else size)
            self.traded.add(p["id"])
            days_left = (p["expires"] - now) / DAY_MS
            used.append(f"{p['direction']} {p['asset'].removesuffix('USDT')} {p['conviction']}/10 "
                        f"({days_left:.1f} of {p['horizon_days']} days left): {clip(p['catalyst'], 160)}")
        parts = []
        if used:
            parts.append("Analyst calls in force: " + "; ".join(used))
        if stopped:
            parts.append("Dropped: " + "; ".join(stopped))
        self.why = (". ".join(parts) + ".") if parts else "No analyst calls in force: flat."
        return out

    def summary(self) -> dict:
        return {**super().summary(), "journal": self.journal_path, "ideas_traded": len(self.traded),
                "ideas_stopped": len(self.stopped)}
