"""Cash-and-carry basis trade: long spot, short the perpetual future, collect funding."""
from __future__ import annotations

import math
from typing import Sequence

from sandbox.agents.indicators import check_window
from sandbox.portfolio.base import make_context
from sandbox.portfolio.leverage import POSTING_LEVERAGE
from sandbox.research import liquid_symbols
from sandbox.types import (
    Agent, ClosePosition, Direction, MarketOrder, MarketSnapshot, OpenPosition, Order, PortfolioView, Side,
)

# Share of the portfolio's value placed in each leg: the spot leg is paid in full and the short
# posts 1/POSTING_LEVERAGE of its size as margin, keeping 3% back for fees.
INVESTED = 0.97 / (1 + 1 / POSTING_LEVERAGE)


def funding_apr(market: MarketSnapshot, symbol: str, days: float) -> float | None:
    """`symbol`'s funding over the last `days` days as a yearly rate (0.1 = shorts earned 10%/yr)."""
    rates = market.funding(symbol, days) if hasattr(market, "funding") else []
    return sum(r for _, r in rates) * 365 / days if rates else None


class BasisTrade(Agent):
    """Buys a coin on spot and shorts the same quantity of its perpetual future. Price moves
    cancel out (the hedge is delta-neutral); what's left is the funding the short collects, which
    is positive most of the time because traders pay to hold leveraged longs.

    Holds up to `n_assets` coins with the best funding over the last `lookback_days`, among the
    `universe_size` most traded coins with a perpetual market (`universe_size` = 1: the first
    symbol, e.g. Bitcoin, only). A coin is entered when that funding is worth at least `min_apr` a
    year and kept until it falls below `exit_apr`; otherwise the money waits in cash. Each coin gets
    an equal share of ~81% of the portfolio per leg (the rest backs the shorts' margin and fees);
    holdings are resized when they drift more than 25% from that. Uses cross margin, so the spot
    leg and the short back each other. Needs funding data (`run --funding`).
    """

    cross_margin = True

    def __init__(self, n_assets: int = 1, universe_size: int = 1, min_apr: float = 0.05, exit_apr: float = 0.0,
                 lookback_days: int = 7, rebalance_every: int = 24, cost_rate: float = 0.0015,
                 name: str | None = None):
        super().__init__(name)
        check_window(n_assets, label="n_assets")
        check_window(universe_size, label="universe_size")
        check_window(lookback_days, label="lookback_days")
        check_window(rebalance_every, label="rebalance_every")
        if not (math.isfinite(min_apr) and math.isfinite(exit_apr) and exit_apr <= min_apr):
            raise ValueError("need finite exit_apr <= min_apr")
        self.n_assets = n_assets
        self.universe_size = universe_size
        self.min_apr = min_apr
        self.exit_apr = exit_apr
        self.lookback_days = lookback_days
        self.rebalance_every = rebalance_every
        self.cost_rate = cost_rate
        self.on_start(())

    def on_start(self, symbols: Sequence[str]) -> None:
        self._bar = -1
        self._decided = False
        self.entries = 0
        self.reason = ""
        self.carrying: dict[str, float] = {}  # coin -> funding APR when last checked

    def decide(self, market: MarketSnapshot, portfolio: PortfolioView) -> list[Order]:
        self._bar += 1
        if self._decided and self._bar % self.rebalance_every:
            return []
        ctx = make_context(market, portfolio, self._bar)
        if ctx is None:
            return []
        self._decided = True
        perps = getattr(market, "perps", None)
        tradable = set(market.symbols) if perps is None else set(perps)
        candidates = [s for s in liquid_symbols(market, ctx.bars_per_day, self.universe_size) if s in tradable]
        aprs = {s: a for s in candidates if (a := funding_apr(market, s, self.lookback_days)) is not None}
        keep = [s for s in self.carrying if aprs.get(s, -math.inf) >= self.exit_apr]
        new = [s for s in sorted(aprs, key=lambda s: -aprs[s]) if s not in keep and aprs[s] >= self.min_apr]
        chosen = (keep + new)[:self.n_assets]
        left = [s for s in self.carrying if s not in chosen]
        notes = [f"carrying {s.removesuffix('USDT')}: funding over the last {self.lookback_days} days is worth "
                 f"{aprs[s]:.1%} a year to the short" for s in chosen]
        notes += [f"leaving {s.removesuffix('USDT')}: funding fell to "
                  + (f"{aprs[s]:.1%}" if s in aprs else "unknown") + f" a year (leave below {self.exit_apr:.0%})" for s in left]
        if not chosen and not left:
            best = max(aprs, key=aprs.get, default=None)
            notes.append(f"nothing worth carrying (enter at {self.min_apr:.0%} a year"
                         + (f"; best is {best.removesuffix('USDT')} at {aprs[best]:.1%}" if best else "") + ")")
        self.reason = ("Basis trade: long spot, short the perpetual, collecting funding. "
                       + "; ".join(notes) + ".")
        self.entries += sum(1 for s in chosen if s not in self.carrying)
        self.carrying = {s: aprs[s] for s in chosen}
        return self._orders(market, portfolio, chosen)

    def _orders(self, market: MarketSnapshot, portfolio: PortfolioView, chosen: list[str]) -> list[Order]:
        """Exits first, then spot buys, then shorts sized to match the spot exactly.

        Growing is limited by cash (the spot leg must be paid for in full, plus the short's
        margin and fees), and the short is always set to the spot quantity after the trade, so the
        two legs stay matched even when cash runs short.
        """
        equity = portfolio.equity
        if equity <= 0:
            return []
        c = self.cost_rate
        cash = portfolio.cash
        exits: list[Order] = []
        buys: list[Order] = []
        shorts_out: list[Order] = []
        shorts: dict[str, list] = {}
        for p in portfolio.positions:
            shorts.setdefault(p.symbol, []).append(p)

        def close_value(p, share: float, price: float) -> float:
            pnl = p.quantity * (p.entry_price - price) if p.direction == Direction.SHORT else p.quantity * (price - p.entry_price)
            return share * (p.margin + pnl - p.quantity * price * c)

        for symbol in sorted(({*portfolio.holdings} | set(shorts)) - set(chosen)):  # leave this coin
            price = market.price(symbol)
            if symbol in portfolio.holdings:
                q = portfolio.holdings[symbol].quantity
                exits.append(MarketOrder(symbol, Side.SELL, q))
                cash += q * price * (1 - c)
            for p in shorts.get(symbol, []):
                exits.append(ClosePosition(p.id))
                cash += close_value(p, 1.0, price)

        spot_after: dict[str, float] = {}
        grow: dict[str, float] = {}
        for symbol in chosen:
            price = market.price(symbol)
            want = equity * INVESTED / len(chosen) / price
            spot = portfolio.holdings[symbol].quantity if symbol in portfolio.holdings else 0.0
            if spot > want * 1.25:  # grew well past its share (the price rose): trim
                exits.append(MarketOrder(symbol, Side.SELL, spot - want))
                cash += (spot - want) * price * (1 - c)
                spot = want
            elif spot < want * 0.75:  # new, or shrank well below its share
                grow[symbol] = want - spot
            spot_after[symbol] = spot

        # Each unit grown costs its spot price plus the short's margin, with fees on both legs.
        unit = {s: market.price(s) * (1 + c + 1 / POSTING_LEVERAGE + c) for s in grow}
        need = sum(q * unit[s] for s, q in grow.items())
        scale = min(1.0, max(0.0, cash) * 0.99 / need) if need > 0 else 0.0
        for symbol, q in grow.items():
            q *= scale
            if q * market.price(symbol) > equity * 1e-4:
                buys.append(MarketOrder(symbol, Side.BUY, q))
                spot_after[symbol] += q

        for symbol, spot in spot_after.items():  # the short matches the spot holding
            price = market.price(symbol)
            held = [p for p in shorts.get(symbol, []) if p.direction == Direction.SHORT]
            short = sum(p.quantity for p in held)
            if short > spot * 1.02 + 1e-12:
                share = (short - spot) / short
                exits += [ClosePosition(p.id) if share >= 1 else ClosePosition(p.id, p.quantity * share) for p in held]
            elif spot > short * 1.02 + 1e-12:
                shorts_out.append(OpenPosition(symbol, Direction.SHORT, (spot - short) * price / POSTING_LEVERAGE,
                                               POSTING_LEVERAGE, quantity=spot - short))
        return exits + buys + shorts_out

    def summary(self) -> dict:
        return {"n_assets": self.n_assets, "min_apr": self.min_apr, "entries": self.entries,
                "carrying": {s: round(a, 4) for s, a in self.carrying.items()}}
