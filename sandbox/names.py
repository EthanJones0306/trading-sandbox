"""Plain-English names for the dashboard.

Results files record technical names: a run is its file name ("live-news"), an agent its class and
settings ("DualMomentum(lookback_days=90,top_k=3)"). Those stay as they are, since links, the audit
and the CLI use them. This module only turns them into names a person can read.
"""
from __future__ import annotations

import re
from functools import lru_cache

from sandbox.agents import REGISTRY
from sandbox.agents.catalog import OVERVIEWS

# Run file name -> (title, one-line description). A run missing here gets a tidied file name.
RUNS: dict[str, tuple[str, str]] = {
    "live-news": ("Crypto news trading", "Trades the free AI model's news predictions on 10 large coins"),
    "live-claude-crypto": ("Claude: crypto news trading", "Trades Claude's own predictions on the same 10 large coins"),
    "live-claude-stocks": ("Claude: US stock news trading",
                           "Trades Claude's own predictions on 6 US stocks and 2 index funds"),
    "live-main": ("Crypto strategies and swarms",
                  "Trend and momentum rules against teams of strategies, on Bitcoin, Ethereum and Solana"),
    "live-stocks": ("US stocks: news, trend and momentum",
                    "The free AI model's stock predictions against simple rules, on 6 US stocks and 2 index funds"),
    "etf-leverage-hold-sso": ("Holding SSO, a 2x S&P 500 fund", "Buy and hold a ready-made leveraged fund"),
    "etf-leverage-hold-upro": ("Holding UPRO, a 3x S&P 500 fund", "Buy and hold a ready-made leveraged fund"),
    "etf-leverage-hold-qld": ("Holding QLD, a 2x Nasdaq-100 fund", "Buy and hold a ready-made leveraged fund"),
    "etf-leverage-hold-tqqq": ("Holding TQQQ, a 3x Nasdaq-100 fund", "Buy and hold a ready-made leveraged fund"),
    "etf-leverage-spy-03pct": ("S&P 500 with borrowed money at 3%", "Leveraged holding and trend rules on SPY"),
    "etf-leverage-spy-06pct": ("S&P 500 with borrowed money at 6%", "Leveraged holding and trend rules on SPY"),
    "etf-leverage-qqq-03pct": ("Nasdaq-100 with borrowed money at 3%", "Leveraged holding and trend rules on QQQ"),
    "etf-leverage-qqq-06pct": ("Nasdaq-100 with borrowed money at 6%", "Leveraged holding and trend rules on QQQ"),
    "crypto-basis-2018-2026": ("Crypto basis trade", "Collecting futures funding payments while hedged against price"),
    "crypto-leverage-2018-2026": ("Crypto with leverage and shorts",
                                  "Leveraged trend, pairs and hedged momentum on 44 coins"),
    "crypto-universe-2018-2026": ("Crypto strategies on 44 coins", "Trend, momentum and breakout rules, and swarms of them"),
    "etf-2007-2026": ("Stocks, bonds, gold and property funds", "Every classic strategy on 8 broad index funds"),
    "stocks-2007-2026": ("US stock market sectors", "Every classic strategy on 9 sector funds, SPY and QQQ"),
    "gemini-swarm-jul-oct": ("Gemini managing a crypto swarm", "An AI splits money between strategies, against fixed rules"),
    "gemini-jul-oct": ("Gemini as crypto trader and manager", "An AI trading by itself and managing a swarm"),
    "leaderboard-2025-2026": ("Crypto strategy leaderboard", "Every classic strategy on Bitcoin, Ethereum and Solana"),
    "swarm-full": ("Crypto swarms against single strategies", "Teams of strategies and each member on its own"),
    "swarm-post-cutoff": ("Crypto swarms, recent months only",
                          "The swarm comparison on months after the AI's training data ends"),
}

_KEYS = {cls.__name__: key for key, cls in REGISTRY.items()}
_LLM_NAMES = {"Claude", "Gemini", "Groq", "Mistral", "OpenRouter", "Ollama"}
_ALLOCATORS = {"equal": "equal split", "momentum": "backs recent winners"}
_NAME = re.compile(r"^(\w[\w ]*)(?:\((.*)\))?$")

# Settings in words, in the order they read best. `{}` is the value; percentages use `{:.0%}`.
_SETTINGS = {
    "top_k": "top {:g}", "lookback_days": "{:g}-day lookback", "n_assets": "{:g} coins",
    "universe_size": "from the {:g} most traded", "leverage": "{:g}x", "target_vol": "{:.0%} volatility target",
    "max_leverage": "up to {:g}x", "regime_days": "{:g}-day market filter", "max_drawdown": "{:.0%} drawdown limit",
    "max_weight": "at most {:.0%} per asset", "max_specialist": "at most {:.0%} per strategy",
    "min_apr": "enters above {:.0%} a year", "exit_apr": "leaves below {:.0%} a year",
    "every": "decides every {:g} bars", "allocate_every_days": "re-split every {:g} days",
}


def run_title(run_id: str) -> tuple[str, str | None]:
    """A run's title and one-line description (None when nobody has written one)."""
    if run_id in RUNS:
        return RUNS[run_id]
    text = re.sub(r"[-_]+", " ", run_id.removeprefix("live-")).strip() or run_id
    return text[0].upper() + text[1:], None


@lru_cache(maxsize=2048)
def agent_label(name: str) -> str:
    """An agent's or specialist's recorded name in plain English; unknown names come back unchanged."""
    match = _NAME.match(name)
    if not match:
        return name
    head, inside = match.groups()
    parts = [p.strip() for p in (inside or "").split(",") if p.strip()]
    if head == "Swarm" and parts and "=" not in parts[0]:
        kind = parts.pop(0)
        if kind in _ALLOCATORS:
            words = ["Swarm", _ALLOCATORS[kind]]
        else:  # an AI allocator, named after its provider and any backups: "groq+mistral"
            first, *backups = (p.capitalize() for p in kind.split("+"))
            words = ["Swarm", f"AI manager ({', '.join([first] + [f'{b} backup' for b in backups])})"]
    elif head in _LLM_NAMES and parts and "=" not in parts[0]:
        words = ["AI trader", f"{head} ({parts.pop(0)})"]
    elif head in _KEYS:
        words = [OVERVIEWS[_KEYS[head]]["title"]]
    else:
        return name
    settings = dict(p.partition("=")[::2] for p in parts)
    if head in ("NewsTrader", "LeveredTrend"):  # the standard version of these also shorts
        words.append("long only" if settings.pop("allow_short", "1") == "0" else "long and short")
    return " · ".join(words + _describe(settings))


def _describe(settings: dict[str, str]) -> list[str]:
    out = []
    if "fast_days" in settings and "slow_days" in settings:
        out.append(f"{settings.pop('fast_days')}/{settings.pop('slow_days')}-day averages")
    if settings.get("short_losers") == "1":
        settings.pop("short_losers")
        out.append("also shorts the weakest")
    try:  # thresholds of -100% a year or less never bind
        if float(settings["min_apr"]) <= -1 and float(settings["exit_apr"]) <= -1:
            del settings["min_apr"], settings["exit_apr"]
            out.append("always on, at any funding rate")
    except (KeyError, ValueError):
        pass
    for key, words in _SETTINGS.items():
        if key in settings:
            try:
                out.append(words.format(float(settings[key])))
            except ValueError:
                continue  # not a number: spelled out below
            settings.pop(key)
    return out + [f"{k.replace('_', ' ')} {v}".strip() for k, v in settings.items()]
