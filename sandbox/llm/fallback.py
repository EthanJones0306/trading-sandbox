"""A chain of LLM providers: when one runs out of quota or fails, the next one answers.

`FallbackCaller` has the same interface as `ClaudeCaller` and `OpenAICompatibleCaller`
(ask / usage / reset / disabled / issues / offline / model / effort), so agents and
allocators use it without knowing it is a chain.

For each request:
  1. Every provider's cache is checked, in order. A saved, usable reply from any of them
     wins, so a re-run repeats exactly the decisions it made before, whichever provider
     answered them (even if an earlier provider has its quota back by then).
  2. Otherwise the providers are tried in order, skipping any that is `disabled` (quota
     used up, no API key, a persistent error). A provider that raises, or gives no usable
     reply (e.g. it ran out of tokens), hands the request to the next one.
The chain is `disabled` only when every provider is.
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Sequence

from .caller import OFFLINE_MISS


def _provider(caller: Any) -> str:
    return getattr(caller, "provider", "anthropic")


class FallbackCaller:
    def __init__(self, callers: Sequence[Any]):
        if len(callers) < 2:
            raise ValueError("a fallback chain needs at least two callers")
        self.callers = list(callers)
        self.primary = self.callers[0]
        self.provider = _provider(self.primary)
        self.model = self.primary.model
        self.effort = self.primary.effort
        self.reset()

    @property
    def providers(self) -> list[str]:
        return [_provider(c) for c in self.callers]

    @property
    def offline(self) -> bool:
        return self.primary.offline

    @offline.setter
    def offline(self, value: bool) -> None:
        for c in self.callers:
            c.offline = value

    @property
    def disabled(self) -> str | None:
        if all(c.disabled for c in self.callers):
            return "every provider stopped: " + "; ".join(c.disabled for c in self.callers)
        return None

    def reset(self) -> None:
        for c in self.callers:
            c.reset()
        self.issues: list[str] = []

    def ask(self, system: str, prompt: str, schema: dict) -> dict | None:
        # 1. A saved reply from any provider, so re-runs repeat past decisions exactly.
        for c in self.callers:
            record = c.cached(system, prompt, schema)
            if record is not None and record.get("stop_reason") == "end_turn":
                return self._take(c, c.ask(system, prompt, schema))
        if self.offline:  # replaying a past decision nobody answered: hold, as it did live
            self.issues.append(OFFLINE_MISS)
            return None

        # 2. Live calls, in order, skipping providers that have stopped.
        last_error: Exception | None = None
        for i, c in enumerate(self.callers):
            if c.disabled:
                continue
            try:
                reply = c.ask(system, prompt, schema)
            except Exception as e:  # API errors; the next provider gets the request
                self._take(c, None)
                self.issues.append(f"{_provider(c)} failed ({type(e).__name__}: {e}); {self._next(i)}")
                last_error = e
                continue
            self._take(c, None)
            if reply is not None:
                return reply
            self.issues.append(f"{_provider(c)} gave no usable reply; {self._next(i)}")
        if last_error is not None and self.disabled:
            raise last_error  # nobody can answer any more: report it like a single provider would
        return None

    def usage(self) -> dict:
        """Totals across the chain, plus a per-provider breakdown."""
        parts = [c.usage() for c in self.callers]
        served: Counter[str] = Counter()
        for p in parts:
            served.update(p.get("served_by") or {})
        costs = [p["est_cost_usd"] for p in parts if p.get("est_cost_usd") is not None]
        return {
            "provider": self.provider,
            "fallbacks": self.providers[1:],
            **{k: sum(p[k] for p in parts) for k in ("api_calls", "cache_hits", "input_tokens", "output_tokens")},
            "est_cost_usd": round(sum(costs), 4) if costs else None,
            "served_by": dict(served),
            "by_provider": {
                _provider(c): {"model": c.model, "api_calls": p["api_calls"], "cache_hits": p["cache_hits"],
                               "disabled": c.disabled}
                for c, p in zip(self.callers, parts)
            },
        }

    # --- internals ----------------------------------------------------------

    def _take(self, caller: Any, reply: dict | None) -> dict | None:
        """Move a provider's issues into the chain's list (agents read and extend that one)."""
        self.issues.extend(f"{_provider(caller)}: {i}" for i in caller.issues)
        caller.issues.clear()
        return reply

    def _next(self, i: int) -> str:
        rest = [_provider(c) for c in self.callers[i + 1:] if not c.disabled]
        return f"trying {rest[0]}" if rest else "no provider left for this decision"
