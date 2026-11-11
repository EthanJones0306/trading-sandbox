"""Cross-sectional momentum over a wide universe, rebalanced on a fixed holding period."""
from __future__ import annotations

from sandbox.agents.indicators import check_window, daily_volatility, recent_daily_closes
from sandbox.portfolio.base import Context, WeightStrategy, name
from sandbox.portfolio.policy import DAY_MS
from sandbox.research import liquid_symbols


class CrossSectionalMomentum(WeightStrategy):
    """Every `hold_days`, ranks the `universe_size` most traded symbols by their return over
    `lookback_days`, skipping the latest `skip_days` (to step around short-term reversals),
    and holds the `top_k` best whose return is positive; the rest stays in cash.

    With `inverse_vol` = 1 the picks are weighted by 1 / their `vol_days` daily volatility, so
    calmer assets get more; with 0 each gets 1/top_k. Between rebalances it keeps its targets.
    Momentum over 1-4 weeks is one of the best documented effects in crypto returns.
    Keyword arguments go to WeightStrategy.
    """

    def __init__(self, lookback_days: int = 28, skip_days: int = 0, top_k: int = 5, hold_days: int = 7,
                 vol_days: int = 30, universe_size: int = 20, inverse_vol: int = 1, **kwargs):
        for label, n in (("lookback_days", lookback_days), ("top_k", top_k), ("hold_days", hold_days),
                         ("universe_size", universe_size)):
            check_window(n, label=label)
        check_window(skip_days, minimum=0, label="skip_days")
        check_window(vol_days, minimum=2, label="vol_days")
        if inverse_vol not in (0, 1):
            raise ValueError(f"inverse_vol must be 0 or 1, got {inverse_vol!r}")
        super().__init__(**kwargs)
        self.lookback_days = lookback_days
        self.skip_days = skip_days
        self.top_k = top_k
        self.hold_days = hold_days
        self.vol_days = vol_days
        self.universe_size = universe_size
        self.inverse_vol = inverse_vol
        self.reset()

    def reset(self) -> None:
        self._ranked_at: int | None = None

    def target_weights(self, ctx: Context) -> dict[str, float] | None:
        market, per_day = ctx.market, ctx.bars_per_day
        now = market.time
        # Half a bar of slack, so a weekly rebalance lands every 7 days on the bar grid.
        if self._ranked_at is not None and now - self._ranked_at < self.hold_days * DAY_MS - DAY_MS / (2 * per_day):
            return None
        need = self.lookback_days + self.skip_days + 1
        returns: dict[str, float] = {}
        vols: dict[str, float] = {}
        for symbol in liquid_symbols(market, per_day, self.universe_size):
            closes = recent_daily_closes(market, symbol, per_day, max(need, self.vol_days + 1))
            if len(closes) < need:
                continue  # listed too recently
            end = len(closes) - 1 - self.skip_days
            returns[symbol] = closes[end] / closes[end - self.lookback_days] - 1
            vol = daily_volatility(closes, self.vol_days)
            if vol:
                vols[symbol] = vol
        if not returns:
            return None
        self._ranked_at = now
        winners = sorted((s for s, r in returns.items() if r > 0),
                         key=lambda s: (-returns[s], market.symbols.index(s)))[:self.top_k]
        board = sorted(returns, key=lambda s: -returns[s])[:8]
        self.why = (f"Weekly ranking by {self.lookback_days}-day return among the {len(returns)} most traded: "
                    + ", ".join(f"{name(s)} {returns[s]:+.1%}" for s in board)
                    + f". Holding the top {self.top_k} that rose" + ("" if winners else ": none rose, so cash") + ".")
        weights = {s: 0.0 for s in market.symbols}
        if not winners:
            return weights
        if self.inverse_vol and all(s in vols for s in winners):
            raw = {s: 1 / vols[s] for s in winners}
            # Each pick's share of the invested total (top_k slots), so fewer winners means more cash.
            invested = len(winners) / self.top_k
            total = sum(raw.values())
            for s in winners:
                weights[s] = invested * raw[s] / total
        else:
            for s in winners:
                weights[s] = 1 / self.top_k
        return weights
