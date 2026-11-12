"""Built-in agents and a string-spec factory for picking them from the CLI."""
from __future__ import annotations

import inspect
import math

from sandbox.agents.alt_season import AltSeason
from sandbox.agents.bollinger_reversion import BollingerReversion
from sandbox.agents.breakout import DonchianBreakout
from sandbox.agents.btc_regime import BTCRegime
from sandbox.agents.buy_and_hold import BuyAndHold
from sandbox.agents.dual_momentum import DualMomentum
from sandbox.agents.inverse_vol import InverseVol
from sandbox.agents.macd_trend import MACDTrend
from sandbox.agents.mean_reversion import MeanReversion
from sandbox.agents.random_agent import RandomAgent
from sandbox.agents.rsi_reversion import RSIReversion
from sandbox.agents.sma_crossover import SMACrossover
from sandbox.agents.risk_parity import RiskParity
from sandbox.agents.sma_trend import SMATrend
from sandbox.agents.vol_target_trend import VolTargetTrend
from sandbox.agents.xs_momentum import CrossSectionalMomentum
from sandbox.agents.basis_trade import BasisTrade
from sandbox.agents.hedged_momentum import HedgedMomentum
from sandbox.agents.leveraged_hold import LeveragedHold
from sandbox.agents.news_trader import NewsTrader
from sandbox.agents.levered_trend import LeveredTrend
from sandbox.agents.pairs import PairsTrading
from sandbox.portfolio.leverage import LeveragedStrategy
from sandbox.portfolio.base import WeightStrategy
from sandbox.types import Agent

__all__ = [
    "AltSeason", "BTCRegime", "CrossSectionalMomentum", "DonchianBreakout",
    "BasisTrade", "HedgedMomentum", "LeveragedHold", "LeveredTrend", "NewsTrader", "PairsTrading",
    "BollingerReversion", "BuyAndHold", "DualMomentum", "InverseVol", "MACDTrend", "MeanReversion",
    "RSIReversion", "RandomAgent", "RiskParity", "SMACrossover", "SMATrend", "VolTargetTrend",
    "REGISTRY", "make_agent",
]

# Each value builds the agent with default parameters when called with no arguments.
REGISTRY: dict[str, type[Agent]] = {
    "buy_and_hold": BuyAndHold,
    "random": RandomAgent,
    "sma_crossover": SMACrossover,
    "mean_reversion": MeanReversion,
    "dual_momentum": DualMomentum,
    "inverse_vol": InverseVol,
    "sma_trend": SMATrend,
    "rsi_reversion": RSIReversion,
    "bollinger_reversion": BollingerReversion,
    "macd_trend": MACDTrend,
    "risk_parity": RiskParity,
    "vol_target_trend": VolTargetTrend,
    # Market-wide strategies: the first symbol is the anchor (BTCUSDT, SPY), see sandbox.research.
    "btc_regime": BTCRegime,
    "alt_season": AltSeason,
    "xs_momentum": CrossSectionalMomentum,
    "breakout": DonchianBreakout,
    # Leveraged long/short (perpetual futures; add funding data for realistic costs).
    "levered_trend": LeveredTrend,
    "pairs": PairsTrading,
    "hedged_momentum": HedgedMomentum,
    "basis_trade": BasisTrade,
    "leveraged_hold": LeveragedHold,
    # Trades the research analyst's predictions (python -m sandbox research); for live sessions.
    "news_trader": NewsTrader,
}

# WeightStrategy settings that make_agent accepts for every weight-based agent.
_WEIGHT_STRATEGY_PARAMS = [
    # cost_rate is left out: the CLI sets it from the run's --fee-bps/--slippage-bps.
    p for p in inspect.signature(WeightStrategy).parameters if p not in ("overlays", "name", "cost_rate")
]
_LEVERAGED_PARAMS = [p for p in inspect.signature(LeveragedStrategy).parameters if p not in ("name", "cost_rate")]


def make_agent(spec: str) -> Agent:
    """Build an agent from "key" or "key:param=value,param=value".

    Values are parsed as int when possible, otherwise float (pass booleans as 0/1).
    A parameterised agent is named after its class and params in signature order, e.g.
    "sma_crossover:slow=30,fast=10" -> "SMACrossover(fast=10,slow=30)". Weight-based
    agents also take WeightStrategy's settings (except overlays and name), named after
    the agent's own params, e.g. "dual_momentum:max_drawdown=0.2,top_k=1" ->
    "DualMomentum(top_k=1,max_drawdown=0.2)".
    Raises ValueError for an unknown key, unknown or repeated param, or bad value.
    """
    key, _, param_text = spec.partition(":")
    key = key.strip()
    if key not in REGISTRY:
        raise ValueError(f"unknown agent {key!r}; valid keys: {', '.join(REGISTRY)}")
    cls = REGISTRY[key]
    valid_params = _valid_params(cls)

    params: dict[str, int | float] = {}
    for item in filter(None, (part.strip() for part in param_text.split(","))):
        param, sep, raw_value = (s.strip() for s in item.partition("="))
        if not sep or not param or not raw_value:
            raise ValueError(f"malformed parameter {item!r} in {spec!r}; expected param=value")
        if param not in valid_params:
            raise ValueError(
                f"unknown parameter {param!r} for {key!r}; valid parameters: "
                f"{', '.join(valid_params) or '(none)'}; valid keys: {', '.join(REGISTRY)}"
            )
        if param in params:
            raise ValueError(f"parameter {param!r} given more than once in {spec!r}")
        params[param] = _parse_number(raw_value)

    if not params:
        return cls()
    ordered = {p: params[p] for p in valid_params if p in params}
    name = f"{cls.__name__}({','.join(f'{p}={v}' for p, v in ordered.items())})"
    return cls(**ordered, name=name)


def _valid_params(cls: type[Agent]) -> list[str]:
    """The agent's own named constructor params, then WeightStrategy's settings if it is one."""
    own = [
        p.name for p in inspect.signature(cls).parameters.values()
        if p.name != "name" and p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD)
    ]
    if issubclass(cls, WeightStrategy):
        own += [p for p in _WEIGHT_STRATEGY_PARAMS if p not in own]
    if issubclass(cls, LeveragedStrategy):
        own += [p for p in _LEVERAGED_PARAMS if p not in own]
    return own


def _parse_number(text: str) -> int | float:
    """Parse a finite int, falling back to float."""
    try:
        return int(text)
    except ValueError:
        pass
    try:
        value = float(text)
    except ValueError:
        raise ValueError(f"parameter value {text!r} is not a number") from None
    if not math.isfinite(value):
        raise ValueError(f"parameter value {text!r} must be finite")
    return value
