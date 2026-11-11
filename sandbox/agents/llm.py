"""Claude-powered trading agent.

Every `decide_every` bars it sends Claude a compact summary of each asset's recent
price action plus the current portfolio, and gets back target weights (a share of
portfolio value per asset; the rest stays in cash) with a short rationale. Plain code
turns those weights into spot orders, so position sizing, fees and cash handling stay
in tested code rather than in the model's output.

By default assets are anonymized (ASSET_A, ...), prices are indexed to 100 at the
start and dates are hidden, so the model cannot recall what really happened next.
Every response is cached on disk by a hash of the exact request, so re-running the
same backtest is free and gives identical results.
"""
from __future__ import annotations

import json
import math
import os
import string
from datetime import datetime, timezone
from statistics import fmean, pstdev
from typing import Any, Mapping, Sequence

from sandbox.llm import DEFAULT_MODEL, EFFORTS, make_caller, parse_allocations, supports_effort  # noqa: F401 (DEFAULT_MODEL re-exported)

# How each provider is named on the leaderboard.
PROVIDER_LABELS = {"anthropic": "Claude", "gemini": "Gemini", "mistral": "Mistral", "groq": "Groq",
                   "openrouter": "OpenRouter", "ollama": "Ollama"}
from sandbox.llm import FALLBACK_BETA, ResponseCache  # noqa: F401 (re-exported)
from sandbox.portfolio.base import Context, build_overlays, clean_weights, fmt_weights, make_context
from sandbox.research import research
from sandbox.portfolio.rebalance import CASH_RESERVE, rebalance_orders  # noqa: F401 (re-exported)
from sandbox.types import Agent, Candle, MarketSnapshot, Order, PortfolioView

DAY_MS = 86_400_000

SYSTEM_PROMPT = """You manage a long-only crypto spot portfolio in a backtest.

At each decision you get a summary of recent market data for each asset and your current portfolio. Choose target weights: the fraction of total portfolio value to hold in each asset. Anything not allocated stays in cash, which earns nothing. Weights are between 0 and 1 and sum to at most 1. You cannot short or use leverage.

Your targets are traded at the next bar's open, and you will not decide again until the next decision point. Every trade pays fees and slippage (the cost is stated in each update), so only change weights when you expect the change to pay for itself. Small differences from your targets are not traded.

Judge only from the data given. Asset names and price levels may be anonymized; do not try to identify the real asset or date. Give a target weight for every asset and a rationale of one or two sentences."""


class LLMAgent(Agent):
    """Asks Claude for target portfolio weights every `decide_every` bars."""

    def __init__(
        self,
        *,
        model: str | None = None,
        effort: str = "medium",
        decide_every: int = 24,
        warmup_days: float = 7.0,
        rebalance_threshold: float = 0.02,
        anonymize: bool = True,
        max_calls: int = 200,
        fee_bps: float = 10.0,
        slippage_bps: float = 5.0,
        cache_dir: str | os.PathLike | None = "data/llm_cache",
        use_fallbacks: bool = True,
        max_tokens: int = 16_000,
        max_weight: float | None = None,
        target_vol: float | None = None,
        vol_lookback_days: float = 30,
        risk_parity: bool = False,
        risk_lookback_days: float = 30,
        max_drawdown: float | None = None,
        cooldown_days: float = 7,
        provider: str = "anthropic",
        base_url: str | None = None,
        json_mode: str = "schema",
        fallback_providers: Sequence[Any] = (),
        brief: bool = False,
        client: Any = None,
        name: str | None = None,
    ):
        if not (isinstance(decide_every, int) and decide_every >= 1):
            raise ValueError("decide_every must be an int >= 1")
        if not (isinstance(max_calls, int) and max_calls >= 0):
            raise ValueError("max_calls must be an int >= 0")
        if not (math.isfinite(warmup_days) and warmup_days >= 0):
            raise ValueError("warmup_days must be a finite number >= 0")
        if not (math.isfinite(rebalance_threshold) and 0 <= rebalance_threshold < 1):
            raise ValueError("rebalance_threshold must be in [0, 1)")
        if effort not in EFFORTS:
            raise ValueError(f"unknown effort {effort!r}")
        extra = {} if provider == "anthropic" else {"base_url": base_url, "json_mode": json_mode}
        llm = make_caller(provider, model=model, effort=effort, max_tokens=max_tokens,
                          use_fallbacks=use_fallbacks, cache_dir=cache_dir, client=client,
                          fallback_providers=fallback_providers, **extra)
        if name is None:
            # Every non-default setting goes in the name, so variants can share a leaderboard.
            parts = [llm.model.removeprefix("claude-"), f"every={decide_every}"]
            for label, value, default in (
                # effort only when the provider uses it, so identical requests share a name
                ("effort", effort if supports_effort(provider, llm.model) else "medium", "medium"),
                ("json", json_mode, "schema"), ("custom_url", int(base_url is not None), 0),
                ("warmup_days", warmup_days, 7.0),
                ("rebalance_threshold", rebalance_threshold, 0.02), ("anonymize", int(anonymize), 1),
                ("max_calls", max_calls, 200), ("max_weight", max_weight, None),
                ("target_vol", target_vol, None), ("vol_lookback_days", vol_lookback_days, 30),
                ("risk_parity", int(bool(risk_parity)), 0), ("risk_lookback_days", risk_lookback_days, 30),
                ("max_drawdown", max_drawdown, None), ("cooldown_days", cooldown_days, 7),
                ("fallback", "+".join(getattr(llm, "providers", [])[1:]), ""),
                ("brief", int(bool(brief)), 0),
            ):
                if value != default:
                    parts.append(f"{label}={value:g}" if isinstance(value, float) else f"{label}={value}")
            name = f"{PROVIDER_LABELS.get(provider, provider)}({','.join(parts)})"
        super().__init__(name)
        self.decide_every = decide_every
        self.warmup_days = warmup_days
        self.rebalance_threshold = rebalance_threshold
        self.anonymize = anonymize
        self.max_calls = max_calls
        self.cost_rate = (fee_bps + slippage_bps) / 10_000
        self.llm = llm
        self.provider = provider
        self.brief = bool(brief)
        self.risk_limits = {
            k: v for k, v in (("max_weight", max_weight), ("target_vol", target_vol),
                              ("risk_parity", bool(risk_parity)), ("max_drawdown", max_drawdown),
                              ("cooldown_days", cooldown_days if max_drawdown is not None else None))
            if v is not None and v is not False  # a 0-day cooldown is a real setting
        }
        # The same overlays every weight strategy uses, applied after Claude's weights.
        self.overlays = build_overlays(
            target_vol=target_vol, vol_lookback_days=vol_lookback_days,
            risk_parity=bool(risk_parity), risk_lookback_days=risk_lookback_days,
            max_weight=max_weight, max_drawdown=max_drawdown, cooldown_days=cooldown_days,
        )
        self._reset()

    @property
    def model(self) -> str:
        return self.llm.model

    @property
    def effort(self) -> str:
        return self.llm.effort

    # --- Agent interface ----------------------------------------------------

    def on_start(self, symbols: Sequence[str]) -> None:
        self._reset()
        letters = string.ascii_uppercase
        self._aliases = {
            s: (f"ASSET_{letters[i]}" if i < 26 else f"ASSET_{i + 1}") if self.anonymize else s
            for i, s in enumerate(symbols)
        }

    def decide(self, market: MarketSnapshot, portfolio: PortfolioView) -> list[Order]:
        if self._start_time is None:
            if not self._aliases:  # used without the runner's on_start
                self.on_start(market.symbols)
            self._start_time = market.time
            self._base_prices = {s: market.price(s) for s in market.symbols}
            self._base_equity = portfolio.equity
        for s in market.symbols:  # a symbol that started trading after the run began
            if s not in self._base_prices:
                self._base_prices[s] = market.price(s)
                self._late_listings = True
        self._bar_index += 1
        ctx = self._context(market, portfolio)
        for overlay in self.overlays:
            overlay.note = None
        if ctx is not None:
            # Checked every bar, even if the agent has been disabled by an API error,
            # so a drawdown breaker keeps protecting the positions it holds.
            for overlay in self.overlays:
                forced = overlay.force(ctx)
                if forced is not None:
                    self._was_forced = True
                    prices = {s: market.price(s) for s in market.symbols}
                    weights = clean_weights(forced, market.symbols)
                    self.reason = f"{overlay.note or 'A risk limit forced the portfolio'}. Targets: {fmt_weights(weights)}."
                    return rebalance_orders(portfolio, prices, weights, threshold=0.0, cost_rate=self.cost_rate)
        if self.llm.disabled:
            return []
        self._bars_since_decision += 1
        if self._was_forced:  # e.g. a breaker's cooldown just ended: decide now, not next day
            self._was_forced = False
            self._bars_since_decision = self.decide_every
        if (market.time - self._start_time) / DAY_MS < self.warmup_days:
            return []
        if self._attempts and self._bars_since_decision < self.decide_every:
            return []
        if ctx is None:
            return []

        # The cap counts decisions whether answered from the cache or the API, so a
        # re-run with the same cache replays exactly the same decisions for free.
        if self._attempts >= self.max_calls:
            if not self._budget_noted:
                self._budget_noted = True
                self.llm.issues.append(f"max_calls={self.max_calls} reached; holding positions from here on")
            return []
        bars_per_day = ctx.bars_per_day  # the market's calendar, so weekends don't distort it
        prompt = self._prompt(market, portfolio, bars_per_day)
        # Count the attempt before calling, so a failed call waits for the next
        # decision point instead of retrying (and spending) on every bar.
        self._attempts += 1
        self._bars_since_decision = 0
        active = [a for s, a in self._aliases.items() if s in set(market.symbols)]
        reply = self.llm.ask(SYSTEM_PROMPT, prompt, self._schema(active))
        if reply is None:
            return []

        weights, rationale, issues = parse_decision(reply["text"], active)
        self.llm.issues.extend(f"{market.time}: {i}" for i in issues)
        if weights is None:
            return []
        by_symbol = {s: weights[a] for s, a in self._aliases.items() if a in weights}
        self._decisions.append({
            "time": market.time,
            "weights": by_symbol,
            "rationale": rationale,
            "equity": portfolio.equity,
            "source": reply["source"],
            "served_by": reply.get("model"),
        })
        targets = clean_weights(by_symbol, market.symbols)
        for overlay in self.overlays:
            targets = clean_weights(overlay.apply(dict(targets), ctx), market.symbols)
        if self.overlays:
            self._decisions[-1]["after_risk_limits"] = targets
        self.reason = " ".join(filter(None, [
            f"AI decision ({reply.get('model') or self.provider}, from {reply['source']}): {rationale}",
            *[o.note for o in self.overlays if o.note], f"Targets: {fmt_weights(targets)}."]))
        prices = {s: market.price(s) for s in market.symbols}
        return rebalance_orders(
            portfolio, prices, targets,
            threshold=self.rebalance_threshold, cost_rate=self.cost_rate,
        )

    def _context(self, market: MarketSnapshot, portfolio: PortfolioView) -> Context | None:
        return make_context(market, portfolio, self._bar_index)

    def summary(self) -> dict:
        return {
            "model": self.model,
            "effort": self.effort,
            "decide_every": self.decide_every,
            "anonymized": self.anonymize,
            **self.llm.usage(),  # api_calls, cache_hits, tokens, est_cost_usd, served_by
            "disabled": self.llm.disabled,
            "issues": list(self.llm.issues),
            "decisions": [{k: v for k, v in d.items() if k != "equity"} for d in self._decisions],
        }

    # --- internals ----------------------------------------------------------

    def _reset(self) -> None:
        self.reason = ""
        # The caller's issue list is this agent's too, so the summary keeps one ordered log.
        self.llm.reset()
        for overlay in self.overlays:
            overlay.reset()
        self._bar_index = -1
        self._was_forced = False
        self._aliases: dict[str, str] = {}
        self._start_time: int | None = None
        self._base_prices: dict[str, float] = {}
        self._base_equity = 0.0
        self._bars_since_decision = 0
        self._attempts = 0
        self._decisions: list[dict] = []
        self._budget_noted = False
        self._late_listings = False

    def _schema(self, assets: Sequence[str]) -> dict:
        return {
            "type": "object",
            "properties": {
                "rationale": {"type": "string", "description": "One or two sentences on your view."},
                "allocations": {
                    "type": "array",
                    "description": "Target weight for every asset, as a fraction of portfolio value.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "asset": {"type": "string", "enum": list(assets)},
                            "weight": {"type": "number"},
                        },
                        "required": ["asset", "weight"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["rationale", "allocations"],
            "additionalProperties": False,
        }

    def _prompt(self, market: MarketSnapshot, portfolio: PortfolioView, bars_per_day: float) -> str:
        lookback = round(30 * bars_per_day) + 1
        assets = {}
        trading = set(market.symbols)
        for s, alias in self._aliases.items():
            if s not in trading:  # not listed yet, or delisted
                continue
            history = market.history(s, lookback)
            scale = 100 / self._base_prices[s] if self.anonymize else 1.0
            assets[alias] = {
                "price": _round_sig(market.price(s) * scale),
                **asset_features(history, bars_per_day),
                "daily_closes_last_14d": [_round_sig(p * scale) for p in daily_closes(history, bars_per_day, 14)],
            }

        equity = portfolio.equity
        holdings = {}
        for s, alias in self._aliases.items():
            h = portfolio.holdings.get(s)
            if h and equity > 0:
                value = h.quantity * market.price(s)
                holdings[alias] = {
                    "weight_pct": round(100 * value / equity, 2),
                    "unrealized_pct": round(100 * (market.price(s) / h.avg_price - 1), 2),
                }
        portfolio_info = {
            "value_index": round(100 * equity / self._base_equity, 2) if self._base_equity else None,
            "cash_pct": round(100 * portfolio.cash / equity, 2) if equity > 0 else None,
            "holdings": holdings,
        }

        recent = []
        for i, d in enumerate(self._decisions[-3:], start=max(1, len(self._decisions) - 2)):
            recent.append({
                "decision": i,
                "weights": {self._aliases[s]: round(w, 3) for s, w in d["weights"].items()},
                "rationale": d["rationale"],
                "portfolio_change_since_pct": round(100 * (equity / d["equity"] - 1), 2) if d["equity"] else None,
            })

        lines = [
            f"Decision {len(self._decisions) + 1}. Bars are {_plural(24 / bars_per_day, 'hour')} apart. "
            f"Next decision in {_plural(self.decide_every, 'bar')} "
            f"(about {_plural(round(self.decide_every / bars_per_day, 2), 'day')}).",
            f"Trading cost: about {self.cost_rate * 100:.2f}% of the amount traded (fees plus slippage).",
        ]
        if not self.anonymize:
            lines.append(f"Current time: {datetime.fromtimestamp(market.time / 1000, tz=timezone.utc):%Y-%m-%d %H:%M} UTC.")
        else:
            lines.append("Prices are indexed: each asset was 100 when this backtest started."
                         if not self._late_listings else
                         "Prices are indexed: each asset was 100 when this backtest started, or when it started "
                         "trading if that was later. Assets can start or stop trading during the backtest.")
        if self.risk_limits:
            lines.append(f"Risk limits applied to your weights before trading: {_describe_limits(self.risk_limits)}.")
        if self.brief:
            days_per_year = market.bars_per_year / bars_per_day if getattr(market, "bars_per_year", None) else 365.0
            context = research(market, bars_per_day, days_per_year=days_per_year)
            lines += ["", "Market research briefing (computed from all assets' prices; the anchor is the "
                          "first asset):", context.brief(lambda s: self._aliases.get(s, s))]
        lines += [
            "",
            "Market (returns and distances in %; volatility is daily):",
            json.dumps(assets, indent=1),
            "",
            "Portfolio (value_index was 100 at the start):",
            json.dumps(portfolio_info, indent=1),
            "",
            "Your recent decisions:",
            json.dumps(recent, indent=1) if recent else "None yet - this is your first decision.",
        ]
        return "\n".join(lines)


# --- pure helpers (tested directly) -----------------------------------------

def asset_features(history: Sequence[Candle], bars_per_day: float) -> dict[str, float | None]:
    """Returns, volatility and trend features from bars up to now; None where history is too short."""
    closes = [c.close for c in history]
    last = closes[-1]

    def bars(days: float) -> int:
        return max(1, round(days * bars_per_day))

    out: dict[str, float | None] = {}
    for days in (1, 3, 7, 30):
        k = bars(days)
        out[f"return_{days}d"] = _pct(last / closes[-1 - k] - 1) if len(closes) > k else None
    for days in (7, 30):
        window = closes[-(bars(days) + 1):]
        if len(window) == bars(days) + 1 and len(window) >= 3:
            log_returns = [math.log(b / a) for a, b in zip(window, window[1:])]
            out[f"volatility_{days}d"] = _pct(pstdev(log_returns) * math.sqrt(bars_per_day))
        else:
            out[f"volatility_{days}d"] = None
    for days in (7, 30):
        window = closes[-bars(days):]
        out[f"vs_{days}d_average"] = _pct(last / fmean(window) - 1) if len(window) == bars(days) else None
    month = history[-bars(30):]
    if len(month) == bars(30):
        high, low = max(c.high for c in month), min(c.low for c in month)
        out["from_30d_high"] = _pct(last / high - 1)
        out["position_in_30d_range"] = round(100 * (last - low) / (high - low), 1) if high > low else None
    else:
        out["from_30d_high"] = out["position_in_30d_range"] = None
    return out


def daily_closes(history: Sequence[Candle], bars_per_day: float, days: int) -> list[float]:
    """One close per day for the last `days` days (oldest first), ending with the latest close."""
    step = max(1, round(bars_per_day))
    picks = [history[i].close for i in range(len(history) - 1, -1, -step)][:days]
    return picks[::-1]


def parse_decision(text: str, assets: Sequence[str]) -> tuple[dict[str, float] | None, str, list[str]]:
    """Parse Claude's JSON reply into weights per asset; see `parse_allocations`."""
    return parse_allocations(text, assets, key="asset")


def _describe_limits(limits: Mapping[str, Any]) -> str:
    parts = []
    if "risk_parity" in limits:
        parts.append("weights are reshaped so each held asset contributes equal risk")
    if "target_vol" in limits:
        parts.append(f"total exposure is scaled toward {limits['target_vol'] * 100:g}% yearly volatility")
    if "max_weight" in limits:
        parts.append(f"no asset above {limits['max_weight'] * 100:g}%")
    if "max_drawdown" in limits:
        parts.append(f"after a {limits['max_drawdown'] * 100:g}% drawdown the portfolio goes to cash "
                     f"for {_plural(limits['cooldown_days'], 'day')}")
    return "; ".join(parts)


def _plural(n: float, unit: str) -> str:
    return f"{n:g} {unit}" if n == 1 else f"{n:g} {unit}s"


def _pct(x: float) -> float:
    return round(100 * x, 2)


def _round_sig(x: float, digits: int = 6) -> float:
    return float(f"{x:.{digits}g}")
