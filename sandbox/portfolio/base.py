"""Weight-based strategies: signal -> target weights -> risk overlays -> rebalance rules -> orders.

A strategy only says what it wants to hold (`target_weights`). The shared pipeline
here applies risk overlays, decides whether a trade is due, and turns weights into
orders. Every weight-based agent, including the Claude agent, uses the same steps.
"""
from __future__ import annotations

import math
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Mapping, Sequence

from sandbox.portfolio.policy import DAY_MS, RebalancePolicy
from sandbox.portfolio.rebalance import rebalance_orders
from sandbox.types import Agent, MarketSnapshot, Order, PortfolioView


@dataclass(frozen=True)
class Context:
    """Everything a strategy or overlay may look at for one bar. Only closed bars."""
    market: MarketSnapshot
    portfolio: PortfolioView
    bars_per_day: float
    bar_index: int  # position of this bar in the run (0 = first bar); decisions start at bar 1
    bars_per_year: float | None = None  # from the market's calendar when known (see `annualization`)

    @property
    def annualization(self) -> float:
        """Bars per year: the factor that turns per-bar variance into yearly variance."""
        return self.bars_per_year or 365 * self.bars_per_day

    def current_weights(self) -> dict[str, float]:
        """Share of portfolio value held in each symbol right now (0 for none)."""
        equity = self.portfolio.equity
        weights = {s: 0.0 for s in self.market.symbols}
        if equity > 0:
            for s, h in self.portfolio.holdings.items():
                if s in weights:
                    weights[s] = h.quantity * self.market.price(s) / equity
        return weights


def name(symbol: str) -> str:
    """A symbol as people say it: BTC for BTCUSDT."""
    return symbol[:-4] if symbol.endswith("USDT") else symbol


def fmt_weights(weights: Mapping[str, float]) -> str:
    """Targets in words, e.g. "BTC 33%, ETH 33%, cash 34%" (or "all cash")."""
    held = [(s, w) for s, w in sorted(weights.items(), key=lambda kv: -kv[1]) if w > 0.0005]
    cash = 1 - sum(w for _, w in held)
    parts = [f"{name(s)} {w:.0%}" for s, w in held] + ([f"cash {cash:.0%}"] if cash > 0.005 else [])
    return ", ".join(parts) if held else "all cash"


class RiskOverlay(ABC):
    """Reshapes or overrides target weights. Overlays run in order after the strategy.

    * `apply` runs whenever the strategy produces new targets.
    * `force` runs on EVERY bar before anything else; returning weights makes the
      agent trade to them immediately (e.g. a drawdown breaker going to cash).
    """

    # A sentence on what the overlay just did to the weights (set by apply/force), or None.
    note: str | None = None

    def reset(self) -> None:
        pass

    def force(self, ctx: Context) -> Mapping[str, float] | None:
        return None

    def apply(self, weights: dict[str, float], ctx: Context) -> dict[str, float]:
        return weights

    def summary(self) -> dict:
        return {}


def make_context(market: MarketSnapshot, portfolio: PortfolioView, bar_index: int) -> Context | None:
    """A Context using the market's calendar when it provides one, else the spacing of the last
    two bars (None with fewer than two bars)."""
    recent = market.history(market.symbols[0], 2)
    if len(recent) < 2:
        return None
    per_day = getattr(market, "bars_per_day", None) or DAY_MS / (recent[-1].open_time - recent[-2].open_time)
    return Context(market, portfolio, per_day, bar_index, getattr(market, "bars_per_year", None))


def clean_weights(weights: Mapping[str, float], symbols: Sequence[str]) -> dict[str, float]:
    """Validate weights and return one per symbol (missing = 0). A total above 1 is scaled to 1.

    Raises ValueError for unknown symbols, negative or non-finite weights: those are bugs
    in the strategy, and the runner records them as agent errors.
    """
    out = {s: 0.0 for s in symbols}
    for s, w in weights.items():
        if s not in out:
            raise ValueError(f"weight for unknown symbol {s!r}")
        w = float(w)
        if not math.isfinite(w) or w < 0:
            raise ValueError(f"weight for {s} must be a finite number >= 0, got {w!r}")
        out[s] = w
    total = sum(out.values())
    if total > 1 + 1e-9:
        out = {s: w / total for s, w in out.items()}
    return out


class WeightStrategy(Agent):
    """Base class: subclasses implement `target_weights`; this class does the rest.

    Risk settings (all optional, all off by default):
      target_vol / vol_lookback_days   scale exposure to a yearly volatility target
      risk_parity / risk_lookback_days give each held asset an equal share of risk
      max_weight                       cap any single asset's weight
      max_drawdown / cooldown_days     go to cash after a drawdown, wait, then re-engage
      regime_days                      hold cash while the first symbol (BTC, SPY) is below
                                       its regime_days daily average
    Rebalance rules:
      rebalance_every                  re-evaluate targets every N bars
      min_trade                        skip per-asset changes smaller than this share of value
      max_turnover                     yearly turnover budget (multiple of portfolio value)
    """

    def __init__(
        self,
        *,
        rebalance_every: int = 24,
        min_trade: float = 0.02,
        max_turnover: float | None = None,
        target_vol: float | None = None,
        vol_lookback_days: float = 30,
        risk_parity: bool = False,
        risk_lookback_days: float = 30,
        max_weight: float | None = None,
        max_drawdown: float | None = None,
        cooldown_days: float = 7,
        regime_days: int | None = None,
        overlays: Sequence[RiskOverlay] = (),
        cost_rate: float = 0.0015,
        name: str | None = None,
    ):
        super().__init__(name)
        if not (math.isfinite(min_trade) and 0 <= min_trade < 1):
            raise ValueError("min_trade must be in [0, 1)")
        if not (math.isfinite(cost_rate) and 0 <= cost_rate < 1):
            raise ValueError("cost_rate must be in [0, 1)")
        self.min_trade = min_trade
        self.cost_rate = cost_rate
        self.policy = RebalancePolicy(rebalance_every, max_turnover)
        self.overlays: list[RiskOverlay] = build_overlays(
            target_vol=target_vol, vol_lookback_days=vol_lookback_days,
            risk_parity=risk_parity, risk_lookback_days=risk_lookback_days,
            max_weight=max_weight, max_drawdown=max_drawdown, cooldown_days=cooldown_days,
            regime_days=regime_days,
        ) + list(overlays)
        self._bar_index = -1
        self._had_context = False
        self._was_forced = False
        self.resuming = False
        self.last_targets: dict[str, float] | None = None
        self.why = ""  # set by target_weights: the strategy's reasoning, with its numbers
        self.reason = ""  # the full reason for the latest decision (logged with its trades)

    @abstractmethod
    def target_weights(self, ctx: Context) -> Mapping[str, float] | None:
        """What to hold, as a share of portfolio value per symbol (the rest is cash).

        Return None to keep the current positions (e.g. not enough history yet).
        Use only `ctx` (closed bars). Symbols left out get weight 0.
        """

    def reset(self) -> None:
        """Clear subclass state at the start of a run. Override if you keep state."""

    def on_forced_bar(self, ctx: Context, scheduled: bool) -> None:
        """Called on bars where an overlay forces the trade, so `target_weights` is skipped.

        `scheduled` is True when targets would otherwise have been due. Override to keep
        internal state moving while forced (the swarm keeps its specialists' records going).
        """

    # --- Agent interface ----------------------------------------------------

    def on_start(self, symbols: Sequence[str]) -> None:
        self._bar_index = -1
        self._had_context = False
        self._was_forced = False
        self.resuming = False
        self.last_targets = None
        self.why = ""
        self.reason = ""
        self.policy.reset()
        for overlay in self.overlays:
            overlay.reset()
        self.reset()

    def decide(self, market: MarketSnapshot, portfolio: PortfolioView) -> list[Order]:
        self._bar_index += 1
        recent = market.history(market.symbols[0], 2)
        if len(recent) < 2:  # bar spacing is unknown until there are two bars
            return []
        # Extra decision bars on top of the schedule: bar 1 (bar 0 can never decide) and
        # the first bar after an overlay stops forcing (e.g. a breaker's cooldown ends).
        first_bar = not self._had_context
        was_forced = self._was_forced
        extra_chance = first_bar or was_forced
        self._had_context = True
        ctx = make_context(market, portfolio, self._bar_index)
        prices = {s: market.price(s) for s in market.symbols}

        for overlay in self.overlays:
            overlay.note = None
        self.why = ""
        for overlay in self.overlays:
            forced = overlay.force(ctx)
            if forced is not None:
                self._was_forced = True
                self.on_forced_bar(ctx, scheduled=first_bar or self.policy.due(ctx))
                weights = clean_weights(forced, market.symbols)
                self.reason = f"{overlay.note or type(overlay).__name__ + ' forced the portfolio'}. Targets: {fmt_weights(weights)}."
                orders = rebalance_orders(portfolio, prices, weights, threshold=0.0, cost_rate=self.cost_rate)
                self.policy.record(orders, prices, ctx)  # never blocked; buys still count
                return orders
        self._was_forced = False

        if not (extra_chance or self.policy.due(ctx)):
            return []
        # True on the off-schedule bar right after a forced period ends (see on_forced_bar).
        self.resuming = was_forced and not self.policy.due(ctx)
        raw = self.target_weights(ctx)
        if raw is None:
            return []
        weights = clean_weights(raw, market.symbols)
        for overlay in self.overlays:
            weights = clean_weights(overlay.apply(dict(weights), ctx), market.symbols)
        self.last_targets = weights
        notes = [o.note for o in self.overlays if o.note]
        self.reason = " ".join(filter(None, [self.why.strip(), *notes, f"Targets: {fmt_weights(weights)}."]))

        orders = rebalance_orders(portfolio, prices, weights, threshold=self.min_trade, cost_rate=self.cost_rate)
        return self.policy.approve(orders, prices, ctx) if orders else []

    def summary(self) -> dict:
        return {
            "policy": self.policy.summary(),
            "overlays": [{"type": type(o).__name__, **o.summary()} for o in self.overlays],
        }


def build_overlays(
    *,
    target_vol: float | None = None,
    vol_lookback_days: float = 30,
    risk_parity: bool = False,
    risk_lookback_days: float = 30,
    max_weight: float | None = None,
    max_drawdown: float | None = None,
    cooldown_days: float = 7,
    regime_days: int | None = None,
) -> list[RiskOverlay]:
    """Standard overlays in a fixed order: breaker, regime filter, risk parity, vol target, position cap.

    The breaker only acts through `force`. The regime filter goes to cash in a downtrend of the
    first symbol. Risk parity reshapes weights, the vol target
    then scales the total, and the cap is applied last as a hard per-asset limit.
    """
    # Validate every setting, even for overlays that are off, so a typo can't hide.
    for label, days in (("vol_lookback_days", vol_lookback_days), ("risk_lookback_days", risk_lookback_days)):
        if isinstance(days, bool) or not (isinstance(days, (int, float)) and math.isfinite(days) and days >= 1):
            raise ValueError(f"{label} must be a number of days >= 1, got {days!r}")
    if isinstance(cooldown_days, bool) or not (
        isinstance(cooldown_days, (int, float)) and math.isfinite(cooldown_days) and cooldown_days >= 0
    ):
        raise ValueError(f"cooldown_days must be a finite number >= 0, got {cooldown_days!r}")
    if risk_parity not in (0, 1):  # True/False or 0/1
        raise ValueError(f"risk_parity must be 0 or 1, got {risk_parity!r}")

    overlays: list[RiskOverlay] = []
    if max_drawdown is None and not risk_parity and target_vol is None and max_weight is None and regime_days is None:
        return overlays
    from sandbox.portfolio import risk  # imported here: risk builds on this module

    if max_drawdown is not None:
        overlays.append(risk.DrawdownBreaker(max_drawdown, cooldown_days))
    if regime_days is not None:
        overlays.append(risk.RegimeFilter(regime_days))
    if risk_parity:
        overlays.append(risk.RiskParity(risk_lookback_days))
    if target_vol is not None:
        overlays.append(risk.VolTarget(target_vol, vol_lookback_days))
    if max_weight is not None:
        overlays.append(risk.PositionCap(max_weight))
    return overlays
