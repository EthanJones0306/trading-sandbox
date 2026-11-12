"""Live session configs (<live dir>/<name>.json) and the time helpers sessions share."""
from __future__ import annotations

import argparse
import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from sandbox import data
from sandbox.cli import DEFAULT_LLM_CACHE, check_costs, resolved_llm_model
from sandbox.llm import EFFORTS, PROVIDERS, parse_fallbacks

from .files import write_json_atomic

NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")
SYMBOL = re.compile(r"^[A-Z0-9]{1,30}$")
SOURCES = ("binance", "tiingo")
OPTIONAL_FIELDS = ("source",)  # absent in configs saved before stock sessions existed
DAY_MS = 86_400_000
MAX_WARMUP_DAYS = 3650
LLM_KEYS = ("provider", "model", "effort", "base_url", "json_mode", "cache")
OPTIONAL_LLM_KEYS = ("fallbacks",)  # absent in sessions saved before fallback providers existed
FIELDS = ("name", "created_at", "started_at", "symbols", "interval", "agents", "swarm_specialists",
          "cash", "fee_bps", "slippage_bps", "warmup_days", "llm")


def validate_name(name: str) -> str:
    if not isinstance(name, str) or not NAME.match(name):
        raise ValueError(f"bad session name {name!r}: use 1-41 lowercase letters, digits, '-' or '_', "
                         "starting with a letter or digit")
    return name


def bar_open(time_ms: int, interval: str) -> int:
    """Open time of the `interval` bar containing `time_ms` (bars are aligned to the epoch, in UTC)."""
    step = data.interval_ms(interval)
    return time_ms // step * step


def utc_text(time_ms: int) -> str:
    return datetime.fromtimestamp(time_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def default_llm(provider: str = "anthropic", model: str | None = None) -> dict[str, Any]:
    """LLM settings as the CLI defaults them, with the model resolved so restarts never change it."""
    return {"provider": provider, "model": resolved_llm_model(provider, model), "effort": "medium",
            "base_url": None, "json_mode": "schema", "cache": DEFAULT_LLM_CACHE}


@dataclass(frozen=True)
class LiveConfig:
    """Everything needed to rebuild a session exactly. Validated on construction."""
    name: str
    created_at: str  # ISO 8601, UTC
    started_at: int  # open_time (ms) of the first bar the agents trade
    symbols: tuple[str, ...]
    interval: str
    agents: tuple[str, ...]
    swarm_specialists: tuple[str, ...] | None
    cash: float
    fee_bps: float
    slippage_bps: float
    warmup_days: float
    llm: dict[str, Any] = field(default_factory=default_llm)
    # Where bars come from: "binance" (crypto, any interval) or "tiingo" (US stocks/ETFs, daily bars).
    source: str = "binance"

    def __post_init__(self):
        validate_name(self.name)
        step = data.interval_ms(self.interval)
        if not isinstance(self.created_at, str) or not self.created_at:
            raise ValueError("created_at must be an ISO time string")
        if not isinstance(self.started_at, int) or isinstance(self.started_at, bool) or self.started_at % step:
            raise ValueError(f"started_at must be the open time (ms) of a {self.interval} bar")
        if self.source not in SOURCES:
            raise ValueError(f"source must be one of {', '.join(SOURCES)}, got {self.source!r}")
        if self.source == "tiingo" and self.interval != "1d":
            raise ValueError("stock/ETF sessions (source tiingo) use daily bars: --interval 1d")
        if not self.symbols or any(not isinstance(s, str) or not SYMBOL.match(s) for s in self.symbols):
            raise ValueError(f"bad symbols {list(self.symbols)}: use Binance symbols like BTCUSDT"
                             if self.source == "binance" else f"bad tickers {list(self.symbols)}: e.g. SPY NVDA")
        if len(set(self.symbols)) != len(self.symbols):
            raise ValueError("symbols must be unique")
        _check_specs("agents", self.agents)
        if self.swarm_specialists is not None:
            _check_specs("swarm_specialists", self.swarm_specialists)
        check_costs(self.cash, self.fee_bps, self.slippage_bps)
        if not 0 <= self.warmup_days <= MAX_WARMUP_DAYS:  # also rejects NaN
            raise ValueError(f"warmup_days must be between 0 and {MAX_WARMUP_DAYS}")
        _check_llm(self.llm)

    @property
    def warmup_start(self) -> int:
        """Open time of the first history bar agents can see."""
        return bar_open(self.started_at - math.ceil(self.warmup_days * DAY_MS), self.interval)

    def args(self) -> argparse.Namespace:
        """The CLI arguments this session's agents are built from (see sandbox.cli.build_agent)."""
        llm = self.llm
        return argparse.Namespace(
            command="live", interval=self.interval, agents=list(self.agents),
            swarm_specialists=None if self.swarm_specialists is None else list(self.swarm_specialists),
            cash=self.cash, fee_bps=self.fee_bps, slippage_bps=self.slippage_bps,
            llm_provider=llm["provider"], llm_model=llm["model"], llm_effort=llm["effort"],
            llm_base_url=llm["base_url"], llm_json=llm["json_mode"], llm_cache=llm["cache"],
            llm_fallback=[f"{p}={m}" for p, m in llm.get("fallbacks", [])],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name, "created_at": self.created_at, "started_at": self.started_at,
            "symbols": list(self.symbols), "interval": self.interval, "agents": list(self.agents),
            "swarm_specialists": None if self.swarm_specialists is None else list(self.swarm_specialists),
            "cash": self.cash, "fee_bps": self.fee_bps, "slippage_bps": self.slippage_bps,
            "warmup_days": self.warmup_days, "llm": dict(self.llm),
            **({"source": self.source} if self.source != "binance" else {}),
        }

    @classmethod
    def from_dict(cls, d: Any) -> LiveConfig:
        if not isinstance(d, dict):
            raise ValueError("a live config must be a JSON object")
        missing = [k for k in FIELDS if k not in d]
        unknown = [k for k in d if k not in FIELDS and k not in OPTIONAL_FIELDS]
        if missing or unknown:
            raise ValueError(f"live config: missing {missing or 'nothing'}, unknown {unknown or 'nothing'}")
        specialists = d["swarm_specialists"]
        return cls(
            name=d["name"], created_at=d["created_at"], started_at=d["started_at"],
            symbols=_list(d, "symbols"), interval=d["interval"], agents=_list(d, "agents"),
            swarm_specialists=None if specialists is None else _list(d, "swarm_specialists"),
            cash=_number(d, "cash"), fee_bps=_number(d, "fee_bps"), slippage_bps=_number(d, "slippage_bps"),
            warmup_days=_number(d, "warmup_days"), llm=d["llm"], source=d.get("source", "binance"),
        )


def new_config(
    name: str,
    *,
    symbols: Sequence[str],
    interval: str,
    agents: Sequence[str],
    now_ms: int,
    swarm_specialists: Sequence[str] | None = None,
    cash: float = 10_000.0,
    fee_bps: float = 10.0,
    slippage_bps: float = 5.0,
    warmup_days: float = 90.0,
    llm: dict[str, Any] | None = None,
    source: str = "binance",
) -> LiveConfig:
    """A session that starts trading with the bar forming at `now_ms`."""
    return LiveConfig(
        name=name,
        created_at=datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        started_at=bar_open(now_ms, interval),
        symbols=tuple(s.upper() for s in symbols),
        interval=interval,
        agents=tuple(agents),
        swarm_specialists=None if swarm_specialists is None else tuple(swarm_specialists),
        cash=float(cash), fee_bps=float(fee_bps), slippage_bps=float(slippage_bps),
        warmup_days=float(warmup_days),
        llm=default_llm() if llm is None else dict(llm),
        source=source,
    )


def config_path(live_dir: str | Path, name: str) -> Path:
    return Path(live_dir) / f"{validate_name(name)}.json"


def save_config(config: LiveConfig, live_dir: str | Path, replace: bool = False) -> Path:
    path = config_path(live_dir, config.name)
    if path.exists() and not replace:
        raise ValueError(f"live session {config.name!r} already exists ({path}); pass --replace to overwrite it")
    write_json_atomic(path, config.to_dict(), indent=2)
    return path


def load_config(live_dir: str | Path, name: str) -> LiveConfig:
    path = config_path(live_dir, name)
    try:
        raw = json.loads(path.read_text())
    except FileNotFoundError:
        raise ValueError(f"no live session {name!r} in {live_dir}") from None
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise ValueError(f"{path} is not valid JSON: {e}") from None
    config = LiveConfig.from_dict(raw)
    if config.name != name:
        raise ValueError(f"{path} holds session {config.name!r}; the file name must match")
    return config


def list_names(live_dir: str | Path) -> list[str]:
    """Names of the session configs in `live_dir`, sorted."""
    directory = Path(live_dir)
    if not directory.is_dir():
        return []
    return sorted(p.stem for p in directory.glob("*.json") if NAME.match(p.stem))


def _list(d: dict, key: str) -> tuple:
    if not isinstance(d[key], list):
        raise ValueError(f"{key} must be a list")
    return tuple(d[key])


def _check_specs(label: str, specs: tuple) -> None:
    if not specs or any(not isinstance(s, str) or not s.strip() for s in specs):
        raise ValueError(f"{label} must be a non-empty list of agent specs")


def _number(d: dict, key: str) -> float:
    value = d[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key} must be a number")
    return float(value)


def _check_llm(llm: Any) -> None:
    if not isinstance(llm, dict) or not set(LLM_KEYS) <= set(llm) <= set(LLM_KEYS + OPTIONAL_LLM_KEYS):
        raise ValueError(f"llm must be an object with: {', '.join(LLM_KEYS)} (and optionally "
                         f"{', '.join(OPTIONAL_LLM_KEYS)})")
    if "fallbacks" in llm:
        fallbacks = llm["fallbacks"]
        # Stored with models resolved, so a restart never switches model.
        if not isinstance(fallbacks, list) or not all(
                isinstance(f, list) and len(f) == 2 and all(isinstance(x, str) and x for x in f) for f in fallbacks):
            raise ValueError("llm fallbacks must be a list of [provider, model] pairs")
        parse_fallbacks(fallbacks)  # known providers, none twice
        if any(p == llm["provider"] for p, _ in fallbacks):
            raise ValueError("llm fallbacks repeat the main provider")
    if llm["provider"] not in ("anthropic", *PROVIDERS):
        raise ValueError(f"unknown llm provider {llm['provider']!r}")
    if llm["effort"] not in EFFORTS:
        raise ValueError(f"unknown llm effort {llm['effort']!r}")
    if llm["json_mode"] not in ("schema", "object"):
        raise ValueError("llm json_mode must be 'schema' or 'object'")
    if not isinstance(llm["cache"], str) or not llm["cache"]:
        raise ValueError("llm cache must be a directory or 'none'")
    for key in ("model", "base_url"):
        if llm[key] is not None and not isinstance(llm[key], str):
            raise ValueError(f"llm {key} must be a string or null")
