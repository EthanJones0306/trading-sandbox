"""Allocators: decide what share of the swarm's capital each specialist gets."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Callable, Mapping, Sequence

from sandbox.portfolio.base import Context
from sandbox.swarm.shadow import SpecialistReport


class Allocator(ABC):
    """Turns specialist reports into a share of capital per specialist name.

    `label` names the allocator in the swarm's default name, e.g. "Swarm(equal)".
    """

    label: str = "allocator"
    # Plain-English limits the swarm applies after the shares (set by the swarm; "" = none).
    limits: str = ""

    def reset(self) -> None:
        """Clear state at the start of a run. Override if you keep state."""

    @abstractmethod
    def allocate(self, ctx: Context, reports: Sequence[SpecialistReport]) -> Mapping[str, float] | None:
        """Share of capital per specialist name, each >= 0, ideally summing to at most 1 (the rest is cash).

        Names left out get 0. Return None to keep the previous allocation. Use only `ctx`
        (closed bars) and `reports`.
        """

    # A sentence on why the latest allocation is what it is (set by allocate).
    why: str = ""

    def applied(self, allocation: Mapping[str, float]) -> None:
        """Told the shares the swarm actually used, after its caps and scaling. Optional."""

    def summary(self) -> dict:
        """Extra JSON-friendly details for the results file."""
        return {}


class EqualAllocator(Allocator):
    """The same share, 1/K, for each of the K specialists, always."""

    label = "equal"

    def allocate(self, ctx: Context, reports: Sequence[SpecialistReport]) -> dict[str, float]:
        self.why = f"Equal shares: each of the {len(reports)} specialists manages 1/{len(reports)} of the money."
        return {r.name: 1.0 / len(reports) for r in reports}


class MomentumAllocator(Allocator):
    """Back the `top_k` specialists with the best positive 30-day shadow Sharpe, in proportion to it.

    Specialists without a Sharpe (too little history, or no movement) are skipped; if none
    has a positive one, everything goes to cash. Until the specialists have 30 days of
    shadow history (no `return_30d` yet), it allocates equally so the swarm isn't idle for
    its first month. Ties keep the order of the reports.
    """

    label = "momentum"

    def __init__(self, top_k: int = 3):
        if not isinstance(top_k, int) or isinstance(top_k, bool) or top_k < 1:
            raise ValueError(f"top_k must be an integer >= 1, got {top_k!r}")
        self.top_k = top_k

    def allocate(self, ctx: Context, reports: Sequence[SpecialistReport]) -> dict[str, float]:
        if all(r.return_30d is None for r in reports):
            self.why = "No 30-day track records yet, so equal shares for now."
            return {r.name: 1.0 / len(reports) for r in reports}
        positive = [r for r in reports if r.sharpe_30d is not None and r.sharpe_30d > 0]
        best = sorted(positive, key=lambda r: r.sharpe_30d, reverse=True)[:self.top_k]
        total = sum(r.sharpe_30d for r in best)
        self.why = (f"Backing the top {self.top_k} by 30-day Sharpe: "
                    + (", ".join(f"{r.name} {r.sharpe_30d:.2f}" for r in best) if best else
                       "none had a positive record, so all cash") + ".")
        return {r.name: r.sharpe_30d / total for r in best}

    def summary(self) -> dict:
        return {"top_k": self.top_k}


# Allocators that build_swarm can make from a name. Each value builds one with no arguments.
ALLOCATORS: dict[str, Callable[..., Allocator]] = {
    "equal": EqualAllocator,
    "momentum": MomentumAllocator,
}
