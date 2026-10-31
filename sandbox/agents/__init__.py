"""Baseline agents and a string-spec factory for picking them from the CLI."""
from __future__ import annotations

import inspect
import math

from sandbox.agents.buy_and_hold import BuyAndHold
from sandbox.agents.mean_reversion import MeanReversion
from sandbox.agents.random_agent import RandomAgent
from sandbox.agents.sma_crossover import SMACrossover
from sandbox.types import Agent

__all__ = ["BuyAndHold", "MeanReversion", "RandomAgent", "SMACrossover", "REGISTRY", "make_agent"]

# Each value builds the agent with default parameters when called with no arguments.
REGISTRY: dict[str, type[Agent]] = {
    "buy_and_hold": BuyAndHold,
    "random": RandomAgent,
    "sma_crossover": SMACrossover,
    "mean_reversion": MeanReversion,
}


def make_agent(spec: str) -> Agent:
    """Build an agent from "key" or "key:param=value,param=value".

    Values are parsed as int when possible, otherwise float. A parameterised
    agent is named after its class and params in signature order, e.g.
    "sma_crossover:slow=30,fast=10" -> "SMACrossover(fast=10,slow=30)".
    Raises ValueError for an unknown key, unknown or repeated param, or bad value.
    """
    key, _, param_text = spec.partition(":")
    key = key.strip()
    if key not in REGISTRY:
        raise ValueError(f"unknown agent {key!r}; valid keys: {', '.join(REGISTRY)}")
    cls = REGISTRY[key]
    valid_params = [p for p in inspect.signature(cls).parameters if p != "name"]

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
