"""Claude as the swarm's allocator: it reads the specialists' reports and decides their shares.

Claude never sizes orders. It returns a share of capital per specialist (the rest is
cash); the swarm combines the specialists' weights and the shared pipeline trades.
Assets are anonymized like the `llm` agent's (ASSET_A, prices indexed to 100, no
dates). Specialist names and descriptions stay visible: knowing what kind of rule
each one follows is general knowledge, not a leak of what happened next.
"""
from __future__ import annotations

import json
import os
import string
from typing import Any, Mapping, Sequence

from sandbox.agents.llm import asset_features, daily_closes
from sandbox.research import research
from sandbox.llm import DEFAULT_MODEL, PROVIDERS, make_caller, parse_allocations
from sandbox.portfolio.base import Context
from sandbox.swarm.allocators import Allocator
from sandbox.swarm.shadow import SpecialistReport

SYSTEM_PROMPT = """You allocate capital across trading strategies ("specialists") that run a long-only crypto spot portfolio in a backtest.

Each specialist follows a fixed rule and says which assets it wants to hold. At each decision you see every specialist's rule, what it wants now, and its simulated track record after costs, plus a summary of the market and the portfolio. Choose a share of capital for each specialist: the portfolio then holds the share-weighted mix of their choices. Shares are between 0 and 1 and sum to at most 1; anything unallocated stays in cash, which earns nothing.

Your allocation is held until the next decision; meanwhile the specialists keep updating what they hold. Changing the mix makes the portfolio trade, and trades pay fees and slippage, so only change shares when you expect it to pay off. Past performance can be noise: weigh how long and how consistently a specialist has worked, and whether its rule suits the current market.

Judge only from the data given. Asset names and price levels are anonymized; do not try to identify the real assets or dates. Give a share for every specialist and a rationale of one or two sentences."""


class ClaudeAllocator(Allocator):
    """Asks an LLM (Claude by default, or any provider in sandbox.llm.PROVIDERS) for a share of
    capital per specialist at each of the swarm's allocation points."""

    def __init__(
        self,
        *,
        model: str | None = None,
        effort: str = "medium",
        max_calls: int = 200,
        fee_bps: float = 10.0,
        slippage_bps: float = 5.0,
        cache_dir: str | os.PathLike | None = "data/llm_cache",
        use_fallbacks: bool = True,
        max_tokens: int = 16_000,
        provider: str = "anthropic",
        base_url: str | None = None,
        json_mode: str = "schema",
        fallback_providers: Sequence[Any] = (),
        brief: bool = False,
        client: Any = None,
    ):
        if not (isinstance(max_calls, int) and not isinstance(max_calls, bool) and max_calls >= 0):
            raise ValueError("max_calls must be an int >= 0")
        self.max_calls = max_calls
        self.cost_rate = (fee_bps + slippage_bps) / 10_000
        extra = {} if provider == "anthropic" else {"base_url": base_url, "json_mode": json_mode}
        self.llm = make_caller(provider, model=model, effort=effort, max_tokens=max_tokens,
                               use_fallbacks=use_fallbacks, cache_dir=cache_dir, client=client,
                               fallback_providers=fallback_providers, **extra)
        self.provider = provider
        self.brief = bool(brief)
        # e.g. "Swarm(claude)", "Swarm(gemini)", or "Swarm(groq:qwen/qwen3.8-27b)" for a non-default model
        default = DEFAULT_MODEL if provider == "anthropic" else PROVIDERS[provider].default_model
        name = "claude" if provider == "anthropic" else provider
        self.label = name if self.llm.model == default else f"{name}:{self.llm.model}"
        # e.g. "Swarm(groq+mistral+gemini)" when other providers take over after the first
        self.label += "".join(f"+{p}" for p in getattr(self.llm, "providers", [])[1:])
        self.reset()

    def reset(self) -> None:
        self.llm.reset()
        self._aliases: dict[str, str] = {}
        self._base_prices: dict[str, float] = {}
        self._base_equity = 0.0
        self._attempts = 0
        self._budget_noted = False
        self._decisions: list[dict] = []
        self._late_listings = False

    def allocate(self, ctx: Context, reports: Sequence[SpecialistReport]) -> dict[str, float] | None:
        if not self._aliases:
            letters = string.ascii_uppercase
            self._aliases = {
                s: f"ASSET_{letters[i]}" if i < 26 else f"ASSET_{i + 1}" for i, s in enumerate(ctx.market.symbols)
            }
            self._base_prices = {s: ctx.market.price(s) for s in ctx.market.symbols}
            self._base_equity = ctx.portfolio.equity
        for s in ctx.market.symbols:  # a symbol that started trading after the run began
            if s not in self._aliases:
                i = len(self._aliases)
                self._aliases[s] = f"ASSET_{string.ascii_uppercase[i]}" if i < 26 else f"ASSET_{i + 1}"
                self._base_prices[s] = ctx.market.price(s)
                self._late_listings = True
        if self.llm.disabled:
            return None
        # Counted whether answered from the cache or the API, so a re-run replays for free.
        if self._attempts >= self.max_calls:
            if not self._budget_noted:
                self._budget_noted = True
                self.llm.issues.append(f"max_calls={self.max_calls} reached; keeping the last allocation")
            return None
        self._attempts += 1

        names = [r.name for r in reports]
        prompt = self._prompt(ctx, reports)
        try:
            reply = self.llm.ask(SYSTEM_PROMPT, prompt, self._schema(names))
        except Exception as e:  # keep the swarm trading on its last allocation; the error is recorded
            who = "Claude" if self.provider == "anthropic" else self.provider
            self.llm.issues.append(f"{ctx.market.time}: {who} call failed ({type(e).__name__}: {e}); "
                                   "keeping the last allocation")
            return None
        if reply is None:
            return None
        shares, rationale, issues = parse_allocations(reply["text"], names, key="specialist")
        self.llm.issues.extend(f"{ctx.market.time}: {i}" for i in issues)
        if shares is None:
            return None
        self._decisions.append({
            "time": ctx.market.time,
            "requested": shares,  # what Claude asked for
            "allocation": shares,  # what the swarm used; replaced by applied()
            "rationale": rationale,
            "equity": ctx.portfolio.equity,
            "source": reply["source"],
            "served_by": reply.get("model"),
            "reports": [r.to_dict() for r in reports],
        })
        self.why = f"AI allocator ({reply.get('model') or self.provider}): {rationale}"
        return shares

    def applied(self, allocation: Mapping[str, float]) -> None:
        if self._decisions:
            self._decisions[-1]["allocation"] = dict(allocation)

    def summary(self) -> dict:
        return {
            "model": self.llm.model,
            "effort": self.llm.effort,
            **self.llm.usage(),
            "disabled": self.llm.disabled,
            "issues": list(self.llm.issues),
            "decisions": [{k: v for k, v in d.items() if k != "equity"} for d in self._decisions],
        }

    # --- prompt ------------------------------------------------------------

    @staticmethod
    def _schema(names: Sequence[str]) -> dict:
        return {
            "type": "object",
            "properties": {
                "rationale": {"type": "string", "description": "One or two sentences on your view."},
                "allocations": {
                    "type": "array",
                    "description": "Share of capital for every specialist.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "specialist": {"type": "string", "enum": list(names)},
                            "weight": {"type": "number"},
                        },
                        "required": ["specialist", "weight"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["rationale", "allocations"],
            "additionalProperties": False,
        }

    def _brief_lines(self, ctx: Context) -> list[str]:
        return _research_lines(ctx, self._aliases) if self.brief else []

    def _prompt(self, ctx: Context, reports: Sequence[SpecialistReport]) -> str:
        market, portfolio, bpd = ctx.market, ctx.portfolio, ctx.bars_per_day
        alias = self._aliases

        specialists = [{
            "name": r.name,
            "rule": r.description,
            "wants_now_pct": {alias[s]: round(100 * w, 1) for s, w in r.weights.items() if w > 0} or "all cash",
            "record": {
                "days_live": round(r.days_live, 1),
                "return_7d_pct": _pct(r.return_7d), "return_30d_pct": _pct(r.return_30d),
                "return_90d_pct": _pct(r.return_90d), "volatility_30d_pct": _pct(r.volatility_30d),
                "sharpe_30d": None if r.sharpe_30d is None else round(r.sharpe_30d, 2),
                "drawdown_pct": _pct(r.drawdown), "max_drawdown_pct": _pct(r.max_drawdown),
                "turnover_30d": round(r.turnover_30d, 2),
            },
        } for r in reports]

        lookback = round(30 * bpd) + 1
        assets = {}
        trading = set(market.symbols)
        for s, a in alias.items():
            if s not in trading:  # delisted
                continue
            history = market.history(s, lookback)
            scale = 100 / self._base_prices[s]
            assets[a] = {
                "price": _sig(market.price(s) * scale),
                **asset_features(history, bpd),
                "daily_closes_last_14d": [_sig(p * scale) for p in daily_closes(history, bpd, 14)],
            }

        equity = portfolio.equity
        holdings = {}
        for s, a in alias.items():
            h = portfolio.holdings.get(s)
            if h and equity > 0:
                holdings[a] = round(100 * h.quantity * market.price(s) / equity, 2)
        portfolio_info = {
            "value_index": round(100 * equity / self._base_equity, 2) if self._base_equity else None,
            "cash_pct": round(100 * portfolio.cash / equity, 2) if equity > 0 else None,
            "holdings_pct": holdings,
        }

        recent = [{
            "decision": i,
            "allocation": {k: round(v, 3) for k, v in d["allocation"].items() if v > 0} or "all cash",
            "rationale": d["rationale"],
            "portfolio_change_since_pct": round(100 * (equity / d["equity"] - 1), 2) if d["equity"] else None,
        } for i, d in enumerate(self._decisions[-3:], start=max(1, len(self._decisions) - 2))]

        lines = [
            f"Decision {len(self._decisions) + 1}.",
            f"Trading cost: about {self.cost_rate * 100:.2f}% of the amount traded (fees plus slippage).",
            "Track records are simulated from each specialist's own choices, after that cost.",
            "Prices are indexed: each asset was 100 when this backtest started." if not self._late_listings else
            "Prices are indexed: each asset was 100 when this backtest started, or when it started trading if "
            "that was later. Assets can start or stop trading during the backtest.",
            *([f"Limits applied after your shares: {self.limits}."] if self.limits else []),
            *self._brief_lines(ctx),
            "",
            "Specialists (percentages; volatility is yearly; turnover is value traded per 30 days as a multiple of capital):",
            json.dumps(specialists, indent=1),
            "",
            "Market (returns and distances in %; volatility is daily):",
            json.dumps(assets, indent=1),
            "",
            "Portfolio (value_index was 100 at the start):",
            json.dumps(portfolio_info, indent=1),
            "",
            "Your recent allocations:",
            json.dumps(recent, indent=1) if recent else "None yet - this is your first decision.",
        ]
        return "\n".join(lines)


def _research_lines(ctx: Context, aliases: Mapping[str, str]) -> list[str]:
    market = ctx.market
    days_per_year = market.bars_per_year / ctx.bars_per_day if getattr(market, "bars_per_year", None) else 365.0
    context = research(market, ctx.bars_per_day, days_per_year=days_per_year)
    return ["", "Market research briefing (computed from all assets' prices; the anchor is the first asset):",
            context.brief(lambda s: aliases.get(s, s))]


def _pct(x: float | None) -> float | None:
    return None if x is None else round(100 * x, 2)


def _sig(x: float, digits: int = 6) -> float:
    return float(f"{x:.{digits}g}")
