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

import hashlib
import json
import math
import os
import string
import tempfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from statistics import fmean, pstdev
from typing import Any, Mapping, Sequence

from sandbox.portfolio.base import Context, build_overlays, clean_weights
from sandbox.portfolio.rebalance import CASH_RESERVE, rebalance_orders  # noqa: F401 (re-exported)
from sandbox.types import Agent, Candle, MarketSnapshot, Order, PortfolioView

DEFAULT_MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# USD per million (input, output) tokens, for the spend estimate only.
PRICES_PER_MTOK = {
    "claude-fable-5-1": (10.0, 50.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}
DAY_MS = 86_400_000
# Errors that will repeat on every call (bad request, auth, permission, unknown model).
PERSISTENT_STATUS = {400, 401, 403, 404}

SYSTEM_PROMPT = """You manage a long-only crypto spot portfolio in a backtest.

At each decision you get a summary of recent market data for each asset and your current portfolio. Choose target weights: the fraction of total portfolio value to hold in each asset. Anything not allocated stays in cash, which earns nothing. Weights are between 0 and 1 and sum to at most 1. You cannot short or use leverage.

Your targets are traded at the next bar's open, and you will not decide again until the next decision point. Every trade pays fees and slippage (the cost is stated in each update), so only change weights when you expect the change to pay for itself. Small differences from your targets are not traded.

Judge only from the data given. Asset names and price levels may be anonymized; do not try to identify the real asset or date. Give a target weight for every asset and a rationale of one or two sentences."""


class LLMAgent(Agent):
    """Asks Claude for target portfolio weights every `decide_every` bars."""

    def __init__(
        self,
        *,
        model: str = DEFAULT_MODEL,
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
        if effort not in ("low", "medium", "high", "xhigh", "max"):
            raise ValueError(f"unknown effort {effort!r}")
        if name is None:
            # Every non-default setting goes in the name, so variants can share a leaderboard.
            parts = [model.removeprefix("claude-"), f"every={decide_every}"]
            for label, value, default in (
                ("effort", effort, "medium"), ("warmup_days", warmup_days, 7.0),
                ("rebalance_threshold", rebalance_threshold, 0.02), ("anonymize", int(anonymize), 1),
                ("max_calls", max_calls, 200), ("max_weight", max_weight, None),
                ("target_vol", target_vol, None), ("vol_lookback_days", vol_lookback_days, 30),
                ("risk_parity", int(bool(risk_parity)), 0), ("risk_lookback_days", risk_lookback_days, 30),
                ("max_drawdown", max_drawdown, None), ("cooldown_days", cooldown_days, 7),
            ):
                if value != default:
                    parts.append(f"{label}={value:g}" if isinstance(value, float) else f"{label}={value}")
            name = f"Claude({','.join(parts)})"
        super().__init__(name)
        self.model = model
        self.effort = effort
        self.decide_every = decide_every
        self.warmup_days = warmup_days
        self.rebalance_threshold = rebalance_threshold
        self.anonymize = anonymize
        self.max_calls = max_calls
        self.cost_rate = (fee_bps + slippage_bps) / 10_000
        self.cache = ResponseCache(cache_dir)
        self.use_fallbacks = use_fallbacks
        self.max_tokens = max_tokens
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
        self._client = client
        self._reset()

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
        self._bar_index += 1
        ctx = self._context(market, portfolio)
        if ctx is not None:
            # Checked every bar, even if the agent has been disabled by an API error,
            # so a drawdown breaker keeps protecting the positions it holds.
            for overlay in self.overlays:
                forced = overlay.force(ctx)
                if forced is not None:
                    self._was_forced = True
                    prices = {s: market.price(s) for s in market.symbols}
                    weights = clean_weights(forced, market.symbols)
                    return rebalance_orders(portfolio, prices, weights, threshold=0.0, cost_rate=self.cost_rate)
        if self._disabled:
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
        recent = market.history(market.symbols[0], 2)

        # The cap counts decisions whether answered from the cache or the API, so a
        # re-run with the same cache replays exactly the same decisions for free.
        if self._attempts >= self.max_calls:
            if not self._budget_noted:
                self._budget_noted = True
                self._issues.append(f"max_calls={self.max_calls} reached; holding positions from here on")
            return []
        bars_per_day = DAY_MS / (recent[-1].open_time - recent[-2].open_time)
        prompt = self._prompt(market, portfolio, bars_per_day)
        # Count the attempt before calling, so a failed call waits for the next
        # decision point instead of retrying (and spending) on every bar.
        self._attempts += 1
        self._bars_since_decision = 0
        reply = self._ask(prompt)
        if reply is None:
            return []

        weights, rationale, issues = parse_decision(reply["text"], list(self._aliases.values()))
        self._issues.extend(f"{market.time}: {i}" for i in issues)
        if weights is None:
            return []
        by_symbol = {s: weights[a] for s, a in self._aliases.items()}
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
        prices = {s: market.price(s) for s in market.symbols}
        return rebalance_orders(
            portfolio, prices, targets,
            threshold=self.rebalance_threshold, cost_rate=self.cost_rate,
        )

    def _context(self, market: MarketSnapshot, portfolio: PortfolioView) -> Context | None:
        recent = market.history(market.symbols[0], 2)
        if len(recent) < 2:
            return None
        return Context(market, portfolio, DAY_MS / (recent[-1].open_time - recent[-2].open_time), self._bar_index)

    def summary(self) -> dict:
        prices = PRICES_PER_MTOK.get(self.model)
        cost = None
        if prices:
            cost = round(self._input_tokens / 1e6 * prices[0] + self._output_tokens / 1e6 * prices[1], 4)
        return {
            "model": self.model,
            "effort": self.effort,
            "decide_every": self.decide_every,
            "anonymized": self.anonymize,
            "api_calls": self._api_calls,
            "cache_hits": self._cache_hits,
            "input_tokens": self._input_tokens,
            "output_tokens": self._output_tokens,
            "est_cost_usd": cost,  # this run's API calls only; cached replies are free
            "served_by": dict(self._served_by),
            "disabled": self._disabled,
            "issues": list(self._issues),
            "decisions": [{k: v for k, v in d.items() if k != "equity"} for d in self._decisions],
        }

    # --- internals ----------------------------------------------------------

    def _reset(self) -> None:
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
        self._issues: list[str] = []
        self._api_calls = 0
        self._cache_hits = 0
        self._input_tokens = 0
        self._output_tokens = 0
        self._served_by: Counter[str] = Counter()
        self._disabled: str | None = None
        self._budget_noted = False

    def _schema(self) -> dict:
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
                            "asset": {"type": "string", "enum": list(self._aliases.values())},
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
        for s, alias in self._aliases.items():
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
            lines.append("Prices are indexed: each asset was 100 when this backtest started.")
        if self.risk_limits:
            lines.append(f"Risk limits applied to your weights before trading: {_describe_limits(self.risk_limits)}.")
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

    def _ask(self, prompt: str) -> dict | None:
        """Return {"text", "source", "model"} or None when there is no usable reply."""
        request = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": prompt}],
            "output_config": {"effort": self.effort, "format": {"type": "json_schema", "schema": self._schema()}},
        }
        if self.use_fallbacks:
            request["betas"] = [FALLBACK_BETA]
            request["fallbacks"] = "default"

        key = self.cache.key(request)
        record = self.cache.get(key)
        if record is not None:
            self._cache_hits += 1
            return self._usable(record, "cache")

        client = self._get_client()
        try:
            response = client.beta.messages.create(**request)
        except TypeError as e:  # raised before sending, e.g. no credentials; will not fix itself
            self._disabled = f"Claude client setup error: {e}"
            raise RuntimeError(f"{self._disabled} Set ANTHROPIC_API_KEY (or run `ant auth login`).") from e
        except Exception as e:
            self._api_calls += 1
            if getattr(e, "status_code", None) in PERSISTENT_STATUS:
                self._disabled = f"Claude API error {e.status_code}: {e}"
            raise
        self._api_calls += 1

        usage = getattr(response, "usage", None)
        self._input_tokens += getattr(usage, "input_tokens", 0) or 0
        self._output_tokens += getattr(usage, "output_tokens", 0) or 0
        record = {
            "stop_reason": response.stop_reason,
            "text": next((b.text for b in response.content if b.type == "text"), ""),
            "model": getattr(response, "model", None),
        }
        self._served_by[record["model"] or "unknown"] += 1
        if record["stop_reason"] in ("end_turn", "refusal", "max_tokens"):
            try:
                self.cache.put(key, record)
            except OSError as e:  # keep the paid reply for this run even if it can't be saved
                self._issues.append(f"could not write reply to cache: {e}")
        return self._usable(record, "api")

    def _usable(self, record: dict, source: str) -> dict | None:
        stop = record.get("stop_reason")
        if stop != "end_turn":
            self._issues.append(f"no decision: stop_reason={stop}; holding")
            return None
        return {**record, "source": source}

    def _get_client(self):
        if self._client is None:
            try:
                import anthropic
            except ImportError as e:
                self._disabled = "the anthropic package is not installed"
                raise RuntimeError(f'{self._disabled}. Run: pip install -e ".[llm]"') from e
            try:
                self._client = anthropic.Anthropic()
            except Exception as e:
                self._disabled = f"could not create Claude client: {e}"
                raise RuntimeError(
                    f"{self._disabled}. Set ANTHROPIC_API_KEY (or run `ant auth login`)."
                ) from e
        return self._client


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
    """Parse Claude's JSON reply into weights per asset.

    Returns (weights or None if unusable, rationale, issues). Missing assets get weight 0,
    out-of-range weights are clipped to [0, 1], and a total above 1 is scaled down to 1.
    """
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None, "", [f"reply was not valid JSON: {str(text)[:200]!r}"]
    if not isinstance(data, dict) or not isinstance(data.get("allocations"), list):
        return None, "", ["reply had no allocations list"]

    issues = []
    weights = {a: 0.0 for a in assets}
    seen = set()
    for item in data["allocations"]:
        if not isinstance(item, dict):
            issues.append(f"ignored allocation {item!r}")
            continue
        asset, weight = item.get("asset"), item.get("weight")
        if asset not in weights:
            issues.append(f"ignored unknown asset {asset!r}")
            continue
        if isinstance(weight, bool) or not isinstance(weight, (int, float)):
            issues.append(f"ignored non-numeric weight for {asset}: {weight!r}")
            continue
        try:
            value = float(weight)
        except OverflowError:  # an integer too large for a float
            value = math.inf
        if math.isnan(value):
            issues.append(f"ignored non-numeric weight for {asset}: {weight!r}")
            continue
        if asset in seen:
            issues.append(f"{asset} listed twice; using the last weight")
        seen.add(asset)
        clipped = min(1.0, max(0.0, value))
        if clipped != value:
            issues.append(f"{asset} weight {weight} clipped to {clipped}")
        weights[asset] = clipped
    missing = [a for a in assets if a not in seen]
    if missing:
        issues.append(f"no weight for {', '.join(missing)}; treated as 0")
    total = sum(weights.values())
    if total > 1 + 1e-9:
        issues.append(f"weights summed to {total:.4f}; scaled down to 1")
        weights = {a: w / total for a, w in weights.items()}
    rationale = str(data.get("rationale", "")).strip()[:1000]
    return weights, rationale, issues


class ResponseCache:
    """Claude replies on disk, one JSON file per request hash. cache_dir=None disables it."""

    def __init__(self, directory: str | os.PathLike | None):
        self.directory = Path(directory) if directory is not None else None

    @staticmethod
    def key(request: dict) -> str:
        blob = json.dumps(request, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(blob.encode()).hexdigest()

    def get(self, key: str) -> dict | None:
        if self.directory is None:
            return None
        try:
            record = json.loads((self.directory / f"{key}.json").read_text())
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            return None
        valid = (
            isinstance(record, dict)
            and isinstance(record.get("stop_reason"), str)
            and isinstance(record.get("text"), str)
        )
        return record if valid else None

    def put(self, key: str, record: dict) -> None:
        """Write atomically via a unique temp file, so concurrent runs can't clash."""
        if self.directory is None:
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.directory, prefix=f".{key[:16]}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(json.dumps(record))
            os.replace(tmp, self.directory / f"{key}.json")
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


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
