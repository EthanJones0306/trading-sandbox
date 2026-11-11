"""The swarm: specialist strategies, each with a shadow record, combined by an allocator into one book."""
from __future__ import annotations

import math
from typing import Mapping, Sequence

from sandbox.portfolio.base import Context, WeightStrategy, clean_weights
from sandbox.portfolio.policy import DAY_MS
from sandbox.swarm.allocators import ALLOCATORS, Allocator
from sandbox.swarm.describe import describe
from sandbox.swarm.shadow import ShadowBook, SpecialistReport

# Registry keys of the eight weight strategies, the default roster.
DEFAULT_SPECIALISTS = (
    "dual_momentum", "inverse_vol", "sma_trend", "rsi_reversion",
    "bollinger_reversion", "macd_trend", "risk_parity", "vol_target_trend",
)


class Swarm(WeightStrategy):
    """Combines specialists' target weights, weighted by an allocator's share of capital per specialist.

    On each of the swarm's decision bars, every specialist gives its targets (cleaned and
    shaped by its OWN overlays' `apply`, e.g. VolTargetTrend's vol target; specialists'
    `force`, e.g. a breaker, is not used and their rebalance settings are ignored). None
    keeps a specialist's previous targets (cash until its first). Each specialist's shadow
    book is updated at the current closes, charging this swarm's `cost_rate`. Every
    `allocate_every_days` (by bar time, from the last allocator call, and on the first
    decision) the allocator gets fresh reports and returns shares; None keeps the previous
    allocation (cash until the first). The combined target per asset is
    Σ_k share_k × weight_k, which then goes through this swarm's own overlays and
    rebalance rules (keyword arguments go to WeightStrategy), so trades net out in one account.

    `max_specialist` caps each share (the excess stays in cash); a total above 1 is scaled
    to 1. The swarm owns its specialists: pass fresh instances and don't use them elsewhere.
    `on_start` resets them, so the same swarm run twice gives identical results.
    """

    def __init__(
        self,
        specialists: Sequence[WeightStrategy],
        allocator: Allocator,
        *,
        allocate_every_days: float = 7,
        max_specialist: float | None = None,
        descriptions: Mapping[str, str] | None = None,
        **kwargs,
    ):
        specialists = list(specialists)
        if not specialists:
            raise ValueError("a swarm needs at least one specialist")
        bad = [type(s).__name__ for s in specialists if not isinstance(s, WeightStrategy)]
        if bad:
            raise TypeError(f"specialists must be WeightStrategy instances, got {', '.join(bad)}")
        names = [s.name for s in specialists]
        duplicates = sorted({n for n in names if names.count(n) > 1})
        if duplicates:
            raise ValueError(f"specialist names must be unique; duplicated: {', '.join(duplicates)}")
        if not isinstance(allocator, Allocator):
            raise TypeError(f"allocator must be an Allocator, got {type(allocator).__name__}")
        if isinstance(allocate_every_days, bool) or not (
            isinstance(allocate_every_days, (int, float)) and math.isfinite(allocate_every_days)
            and allocate_every_days > 0
        ):
            raise ValueError(f"allocate_every_days must be a finite number > 0, got {allocate_every_days!r}")
        if max_specialist is not None and not 0 < max_specialist <= 1:
            raise ValueError(f"max_specialist must be in (0, 1] or None, got {max_specialist!r}")
        unknown = sorted(set(descriptions or {}) - set(names))
        if unknown:
            raise ValueError(f"descriptions for unknown specialists: {', '.join(unknown)}")
        kwargs.setdefault("name", f"Swarm({allocator.label})")
        super().__init__(**kwargs)
        self.specialists = specialists
        self.allocator = allocator
        self.allocate_every_days = allocate_every_days
        self.max_specialist = max_specialist
        self.descriptions = {s.name: (descriptions or {}).get(s.name) or describe(s) for s in specialists}
        allocator.limits = self._describe_limits()
        self._start_run()

    def _describe_limits(self) -> str:
        """Plain-English limits applied after the allocator's shares (empty if none)."""
        parts = []
        if self.max_specialist is not None:
            parts.append(f"no specialist above {self.max_specialist * 100:g}% of capital")
        for o in self.overlays:
            name = type(o).__name__
            if name == "RiskParity":
                parts.append("the combined holdings are reshaped so each asset contributes equal risk")
            elif name == "VolTarget":
                parts.append(f"total exposure is scaled toward {o.target_vol * 100:g}% yearly volatility")
            elif name == "PositionCap":
                parts.append(f"no asset above {o.max_weight * 100:g}% of the portfolio")
            elif name == "RegimeFilter":
                parts.append(f"the portfolio holds cash while the first asset is below its {o.trend_days}-day average")
            elif name == "DrawdownBreaker":
                days = o.cooldown_days
                parts.append(f"after a {o.max_drawdown * 100:g}% drawdown the portfolio goes to cash for "
                             f"{days:g} day{'' if days == 1 else 's'}")
        return "; ".join(parts)

    def _start_run(self) -> None:
        self.books = [ShadowBook(s.name, self.descriptions[s.name], self.cost_rate) for s in self.specialists]
        self.allocation: dict[str, float] = {}  # share per specialist name; the rest is cash
        self.history: list[dict] = []  # every allocation the allocator returned, with its time
        self._targets: list[dict[str, float]] = [{} for _ in self.specialists]
        self._allocated_at: int | None = None  # time of the last allocator call
        self._last_time: int | None = None

    def on_start(self, symbols: Sequence[str]) -> None:
        super().on_start(symbols)
        for specialist in self.specialists:
            specialist.on_start(symbols)
        self.allocator.reset()
        self.allocator.why = ""
        self._start_run()  # after the specialists, so books use the run's cost_rate

    def target_weights(self, ctx: Context) -> dict[str, float]:
        symbols = ctx.market.symbols
        now = ctx.market.time
        previous = self._last_time
        # On the off-schedule bar after the swarm's breaker re-engages, trade the specialists'
        # latest scheduled targets (kept current by on_forced_bar) without touching their
        # records, so the records never depend on when the swarm's own breaker fired.
        if not (self.resuming and previous is not None):
            self._update_specialists(ctx)

        # Allow half the spacing between decisions as slack, so a weekly allocator lands
        # every 7 days on the decision grid rather than drifting to the next decision.
        slack = (now - previous) / 2 if previous is not None else 0
        if self._allocated_at is None or now - self._allocated_at > self.allocate_every_days * DAY_MS - slack:
            self._allocated_at = now
            shares = self.allocator.allocate(ctx, self.reports())
            if shares is not None:
                self.allocation = self._check_allocation(shares)
                self.allocator.applied(dict(self.allocation))
                self.history.append({"time": now, "allocation": dict(self.allocation)})
                allocated = f"New allocation. {self.allocator.why}".strip()
            else:
                allocated = "The allocator kept the previous allocation."
        else:
            allocated = "Allocation unchanged since the last allocator decision."
        shares_text = ", ".join(f"{n} {w:.0%}" for n, w in sorted(self.allocation.items(), key=lambda kv: -kv[1])
                                if w > 0) or "all cash"
        working = [f"{s.name}: {s.why if len(s.why) <= 220 else s.why[:219].rstrip() + '…'}"
                   for s in self.specialists if self.allocation.get(s.name, 0) > 0 and s.why]
        self.why = " ".join([allocated, f"Shares: {shares_text}.", *working])

        combined = {s: 0.0 for s in symbols}
        for specialist, weights in zip(self.specialists, self._targets):
            share = self.allocation.get(specialist.name, 0.0)
            for s, w in weights.items():
                combined[s] += share * w
        return combined

    def on_forced_bar(self, ctx: Context, scheduled: bool) -> None:
        """While the swarm's own breaker holds cash, keep the specialists and their records
        moving on schedule, so a record never depends on the swarm's drawdowns. The
        allocator is not consulted: the swarm's capital is in cash."""
        if scheduled:
            self._update_specialists(ctx)

    def _update_specialists(self, ctx: Context) -> None:
        """Ask every specialist for its targets and update its shadow book (once per bar)."""
        now = ctx.market.time
        if now == self._last_time:
            return
        wanted = [self._specialist_targets(s, ctx) for s in self.specialists]
        # Also price what books still hold in symbols that just left the market (a delisting),
        # so they are marked at their last price and sold.
        trading = set(ctx.market.symbols)
        held = {s for book in self.books for s, w in book.weights.items() if w}
        prices = {s: ctx.market.price(s) for s in (*ctx.market.symbols, *sorted(held - trading))}
        for k, (book, weights) in enumerate(zip(self.books, wanted)):
            if weights is not None:
                self._targets[k] = weights
            elif any(s not in trading for s in self._targets[k]):
                # Kept targets name a symbol that stopped trading: that share is now cash, in
                # the targets and in the book, matching the sale the account was forced into.
                self._targets[k] = {s: w for s, w in self._targets[k].items() if s in trading}
                weights = self._targets[k]
            book.update(now, prices, weights)
        self._last_time = now

    def reports(self) -> list[SpecialistReport]:
        """Every specialist's report as of the latest decision (empty before the first)."""
        if self._last_time is None:
            return []
        return [book.report(self._last_time) for book in self.books]

    @staticmethod
    def _specialist_targets(specialist: WeightStrategy, ctx: Context) -> dict[str, float] | None:
        """The specialist's targets after its own overlays' `apply`, or None to keep its previous ones."""
        specialist.why = ""  # specialists aren't run through decide, which clears it
        raw = specialist.target_weights(ctx)
        if raw is None:
            return None
        weights = clean_weights(raw, ctx.market.symbols)
        for overlay in specialist.overlays:
            weights = clean_weights(overlay.apply(dict(weights), ctx), ctx.market.symbols)
        specialist.last_targets = weights
        return weights

    def _check_allocation(self, shares: Mapping[str, float]) -> dict[str, float]:
        """A share per specialist name: validated, capped at max_specialist, and scaled to total <= 1."""
        out = {s.name: 0.0 for s in self.specialists}
        for name, share in shares.items():
            if name not in out:
                raise ValueError(f"allocation for unknown specialist {name!r}")
            share = float(share)
            if not math.isfinite(share) or share < 0:
                raise ValueError(f"allocation for {name} must be a finite number >= 0, got {share!r}")
            out[name] = share if self.max_specialist is None else min(share, self.max_specialist)
        total = sum(out.values())
        if total > 1:
            out = {name: share / total for name, share in out.items()}
        return out

    def summary(self) -> dict:
        return {
            **super().summary(),
            "allocator": {"label": self.allocator.label, **self.allocator.summary()},
            "allocate_every_days": self.allocate_every_days,
            "max_specialist": self.max_specialist,
            "allocations": [{"time": e["time"], "allocation": dict(e["allocation"])} for e in self.history],
            "reports": [r.to_dict() for r in self.reports()],
        }


def build_swarm(allocator: str | Allocator, specialist_specs: Sequence[str] | None = None, **kwargs) -> Swarm:
    """A Swarm of `make_agent(spec)` specialists (default: all eight weight strategies).

    `allocator` is a key of ALLOCATORS (built with default settings) or an Allocator.
    Keyword arguments go to Swarm. Raises ValueError for an unknown allocator key.
    """
    from sandbox.agents import make_agent  # imported here so sandbox.agents may import the swarm

    if isinstance(allocator, str):
        if allocator not in ALLOCATORS:
            raise ValueError(f"unknown allocator {allocator!r}; valid: {', '.join(ALLOCATORS)}")
        allocator = ALLOCATORS[allocator]()
    specs = DEFAULT_SPECIALISTS if specialist_specs is None else specialist_specs
    return Swarm([make_agent(spec) for spec in specs], allocator, **kwargs)
