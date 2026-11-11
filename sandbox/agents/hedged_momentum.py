"""Altcoin momentum hedged with a Bitcoin short, so it bets on alts beating Bitcoin, not on the market."""
from __future__ import annotations

from sandbox.agents.indicators import check_window, recent_daily_closes
from sandbox.agents.pairs import hedge_ratio
from sandbox.portfolio.base import Context
from sandbox.portfolio.leverage import LeveragedStrategy
from sandbox.portfolio.policy import DAY_MS
from sandbox.research import liquid_symbols


class HedgedMomentum(LeveragedStrategy):
    """Every `hold_days`, goes long the `top_k` strongest of the `universe_size` most traded coins
    (by `momentum_days` return, positive only), `long_exposure` in total split equally, and
    shorts the anchor (first symbol, e.g. BTC) by their combined beta (measured over
    `beta_days`), so a market-wide rise or fall roughly cancels out. With `short_losers` = 1 it
    also shorts the `top_k` weakest coins (beta-hedged with an anchor long), a classic
    long-short momentum book. Keyword arguments go to LeveragedStrategy.
    """

    def __init__(self, momentum_days: int = 28, top_k: int = 5, hold_days: int = 7, beta_days: int = 60,
                 universe_size: int = 20, long_exposure: float = 1.0, short_losers: int = 0,
                 max_leverage: float = 3.0, **kwargs):
        for label, n in (("momentum_days", momentum_days), ("top_k", top_k), ("hold_days", hold_days),
                         ("universe_size", universe_size)):
            check_window(n, label=label)
        check_window(beta_days, minimum=10, label="beta_days")
        if not 0 < long_exposure <= 3:
            raise ValueError(f"long_exposure must be in (0, 3], got {long_exposure!r}")
        if short_losers not in (0, 1):
            raise ValueError(f"short_losers must be 0 or 1, got {short_losers!r}")
        super().__init__(max_leverage=max_leverage, **kwargs)
        self.momentum_days = momentum_days
        self.top_k = top_k
        self.hold_days = hold_days
        self.beta_days = beta_days
        self.universe_size = universe_size
        self.long_exposure = long_exposure
        self.short_losers = short_losers
        self.reset()

    def reset(self) -> None:
        self._ranked_at: int | None = None

    def target_exposures(self, ctx: Context) -> dict[str, float] | None:
        market, per_day = ctx.market, ctx.bars_per_day
        now = market.time
        if self._ranked_at is not None and now - self._ranked_at < self.hold_days * DAY_MS - DAY_MS / (2 * per_day):
            return None
        anchor = market.symbols[0]
        tradable = self.tradable(market)
        if anchor not in tradable:
            return {}
        need = max(self.momentum_days, self.beta_days) + 1
        a = recent_daily_closes(market, anchor, per_day, need)
        if len(a) < need:
            return None
        scores, betas = {}, {}
        for coin in liquid_symbols(market, per_day, self.universe_size)[1:]:
            if coin not in tradable:
                continue
            c = recent_daily_closes(market, coin, per_day, need)
            if len(c) < need:
                continue
            beta = hedge_ratio(c[-self.beta_days - 1:], a[-self.beta_days - 1:])
            if beta is None:
                continue
            scores[coin] = c[-1] / c[-1 - self.momentum_days] - 1
            betas[coin] = min(3.0, max(0.0, beta))
        if not scores:
            return None
        self._ranked_at = now
        ranked = sorted(scores, key=lambda s: (-scores[s], market.symbols.index(s)))
        out: dict[str, float] = {}
        each = self.long_exposure / self.top_k
        top = [s for s in ranked if scores[s] > 0][:self.top_k]
        self.why = (f"Weekly ranking by {self.momentum_days}-day return: "
                    + ", ".join(f"{s.removesuffix('USDT')} {scores[s]:+.1%} (beta {betas[s]:.2f})" for s in top)
                    + f". Long them; short {anchor.removesuffix('USDT')} by their combined beta "
                    f"({sum(each * betas[s] for s in top):.2f}x) so a market-wide move cancels out"
                    + (", and short the weakest" if self.short_losers else "") + ".")
        for coin in [s for s in ranked if scores[s] > 0][:self.top_k]:
            out[coin] = each
            out[anchor] = out.get(anchor, 0.0) - each * betas[coin]
        if self.short_losers:
            for coin in [s for s in reversed(ranked) if scores[s] < 0 and s not in out][:self.top_k]:
                out[coin] = -each
                out[anchor] = out.get(anchor, 0.0) + each * betas[coin]
        return out
