"""Long/short strategies with leverage, traded as perpetual-futures style positions.

A `LeveragedStrategy` says what it wants as signed exposures, each a multiple of portfolio
value: {"BTCUSDT": 1.5} is long 1.5x, {"ETHUSDT": -0.5, "BTCUSDT": 0.5} is a hedged pair.
`exposure_orders` turns that into leveraged positions:

  * Each symbol is held as one or more positions in one direction, in a cross-margin account:
    the positions back each other, and only the whole account can be liquidated, when its
    equity no longer covers their maintenance margin.
  * Exposure is capped at `max_leverage` (gross, longs plus shorts). Margin is posted at 5x
    (or max_leverage / 97% if higher), which leaves free margin to rebalance with.
  * Changes smaller than `min_trade` of portfolio value are skipped. Growing opens another
    position for the difference, shrinking partly closes the positions, and flipping or exiting
    closes them.

Funding is charged by the replay engine when the run has funding data (see replay.Simulation).
"""
from __future__ import annotations

import math
from abc import abstractmethod
from typing import Mapping, Sequence

from sandbox.portfolio.base import Context, make_context
from sandbox.types import Agent, ClosePosition, Direction, MarketSnapshot, OpenPosition, Order, PortfolioView

MARGIN_SHARE = 0.97  # share of portfolio value posted as margin at full exposure; the rest pays fees
# Positions post margin at least at this leverage. Under cross margin the posted margin is only
# an exchange requirement (the account as a whole is what gets liquidated); posting it at 5x
# leaves free margin to rebalance with. The risk taken is set by max_leverage, not by this.
POSTING_LEVERAGE = 5.0


def fmt_exposures(targets: Mapping[str, float]) -> str:
    """Signed targets in words, e.g. "long BTC 150%, short ETH 50%" (or "flat")."""
    from sandbox.portfolio.base import name

    parts = [f"{'long' if x > 0 else 'short'} {name(s)} {abs(x):.0%}"
             for s, x in sorted(targets.items(), key=lambda kv: -abs(kv[1])) if abs(x) > 0.0005]
    return ", ".join(parts) if parts else "flat (no positions)"


def current_exposures(portfolio: PortfolioView, prices: Mapping[str, float]) -> dict[str, float]:
    """Signed exposure per symbol held in leveraged positions, as a multiple of equity."""
    equity = portfolio.equity
    out: dict[str, float] = {}
    if equity <= 0:
        return out
    for p in portfolio.positions:
        sign = 1.0 if p.direction == Direction.LONG else -1.0
        out[p.symbol] = out.get(p.symbol, 0.0) + sign * p.quantity * prices[p.symbol] / equity
    return out


def clean_exposures(targets: Mapping[str, float], symbols: Sequence[str], max_leverage: float) -> dict[str, float]:
    """Validate signed exposures (finite, known symbols); scale them so gross <= max_leverage."""
    out: dict[str, float] = {}
    for s, x in targets.items():
        if s not in symbols:
            raise ValueError(f"exposure for unknown symbol {s!r}")
        x = float(x)
        if not math.isfinite(x):
            raise ValueError(f"exposure for {s} must be finite, got {x!r}")
        if x:
            out[s] = x
    gross = sum(abs(x) for x in out.values())
    if gross > max_leverage:
        out = {s: x * max_leverage / gross for s, x in out.items()}
    return out


def exposure_orders(
    portfolio: PortfolioView,
    prices: Mapping[str, float],
    targets: Mapping[str, float],
    *,
    max_leverage: float,
    min_trade: float = 0.1,
    cost_rate: float = 0.0015,
) -> list[Order]:
    """Orders that move leveraged positions toward signed `targets` (closes first, then opens).

    Positions are opened at leverage max(POSTING_LEVERAGE, max_leverage / MARGIN_SHARE): margin
    posted is a requirement the cross-margined account meets, while the exposure itself is
    capped by `max_leverage` (see clean_exposures).
    """
    equity = portfolio.equity
    if equity <= 0:
        return []
    current = current_exposures(portfolio, prices)
    leverage = max(POSTING_LEVERAGE, max_leverage / MARGIN_SHARE)
    closes: list[Order] = []
    opens: list[tuple[str, Direction, float]] = []  # (symbol, direction, exposure to add)
    # Free margin under cross margin: everything not posted as margin, unrealized P&L included.
    freed = equity - sum(p.margin for p in portfolio.positions)
    for symbol in sorted(set(current) | set(targets)):
        want, have = targets.get(symbol, 0.0), current.get(symbol, 0.0)
        flat = want == 0.0 and have != 0.0
        if not flat and abs(want - have) < min_trade:
            continue
        held = [p for p in portfolio.positions if p.symbol == symbol]
        if have and want * have <= 0:  # exit or flip: close everything in this symbol
            share = 1.0
        elif have and abs(want) < abs(have):  # shrink: close that share of each position
            share = 1 - abs(want) / abs(have)
        else:
            share = 0.0
        for p in held if share else ():
            closes.append(ClosePosition(p.id) if share >= 1 else ClosePosition(p.id, p.quantity * share))
            value = p.quantity * prices[symbol]
            pnl = value - p.quantity * p.entry_price
            freed += share * p.margin - value * share * cost_rate  # its P&L is already in equity
        grow = abs(want) - (abs(have) if want * have > 0 else 0.0)
        if want and grow > 0:
            opens.append((symbol, Direction.LONG if want > 0 else Direction.SHORT, grow))
    # Margin for the opens, scaled down if the cash after the closes can't cover it and its fees
    # (e.g. after losses); tiny leftovers are skipped rather than opened as dust.
    needed = sum(x * equity / leverage * (1 + leverage * cost_rate) for _, _, x in opens)
    budget = max(0.0, freed) * 0.995
    scale = min(1.0, budget / needed) if needed > 0 else 0.0
    orders: list[Order] = list(closes)
    for symbol, direction, x in opens:
        margin = x * equity / leverage * scale
        if margin > equity * 1e-4:
            orders.append(OpenPosition(symbol, direction, margin, leverage))
    return orders


class LeveragedStrategy(Agent):
    """Base class: subclasses implement `target_exposures`; this class sizes and places positions.

    Its account uses cross margin (see engine.Account): the positions of a hedged book back each
    other, and only the account as a whole can be liquidated.

    Settings:
      max_leverage     cap on gross exposure (sum of |exposures|), as a multiple of portfolio value
      rebalance_every  bars between decisions (the CLI makes it once a day on daily bars)
      min_trade        skip changes smaller than this share of portfolio value
    """

    cross_margin = True

    def __init__(self, *, max_leverage: float = 2.0, rebalance_every: int = 24, min_trade: float = 0.1,
                 cost_rate: float = 0.0015, name: str | None = None):
        super().__init__(name)
        if not (math.isfinite(max_leverage) and 0 < max_leverage <= 10):
            raise ValueError(f"max_leverage must be in (0, 10], got {max_leverage!r}")
        if not (isinstance(rebalance_every, int) and rebalance_every >= 1):
            raise ValueError(f"rebalance_every must be an int >= 1, got {rebalance_every!r}")
        if not (math.isfinite(min_trade) and 0 <= min_trade < 1):
            raise ValueError("min_trade must be in [0, 1)")
        self.max_leverage = max_leverage
        self.rebalance_every = rebalance_every
        self.min_trade = min_trade
        self.cost_rate = cost_rate
        self.last_targets: dict[str, float] | None = None
        self.why = ""  # set by target_exposures: the reasoning, with its numbers
        self.reason = ""  # the full reason for the latest decision (logged with its trades)
        self._bar = -1
        self._decisions = 0

    @abstractmethod
    def target_exposures(self, ctx: Context) -> Mapping[str, float] | None:
        """Signed exposure per symbol as a multiple of portfolio value (negative = short).

        Return None to keep the current positions (e.g. not enough history yet). Only shortable
        symbols may be negative or above 1: see `tradable` for the run's perpetual markets.
        """

    def reset(self) -> None:
        """Clear subclass state at the start of a run. Override if you keep state."""

    @staticmethod
    def tradable(market: MarketSnapshot) -> set[str]:
        """Symbols that can be levered or shorted now (all of them without funding data)."""
        perps = getattr(market, "perps", None)
        return set(market.symbols) if perps is None else set(perps)

    def on_start(self, symbols: Sequence[str]) -> None:
        self._bar = -1
        self._decisions = 0
        self.last_targets = None
        self.why = self.reason = ""
        self.reset()

    def decide(self, market: MarketSnapshot, portfolio: PortfolioView) -> list[Order]:
        self._bar += 1
        if self._decisions and self._bar % self.rebalance_every:
            return []
        ctx = make_context(market, portfolio, self._bar)
        if ctx is None:
            return []
        self.why = ""
        raw = self.target_exposures(ctx)
        if raw is None:
            return []
        self._decisions += 1
        targets = clean_exposures(raw, market.symbols, self.max_leverage)
        self.last_targets = targets
        self.reason = " ".join(filter(None, [self.why.strip(), f"Targets: {fmt_exposures(targets)}."]))
        # Positions in symbols that left the market are closed by the engine (delisting).
        prices = {s: market.price(s) for s in {*market.symbols, *(p.symbol for p in portfolio.positions)}}
        return exposure_orders(portfolio, prices, targets, max_leverage=self.max_leverage,
                               min_trade=self.min_trade, cost_rate=self.cost_rate)

    def summary(self) -> dict:
        return {"max_leverage": self.max_leverage, "rebalance_every": self.rebalance_every,
                "last_targets": self.last_targets}
