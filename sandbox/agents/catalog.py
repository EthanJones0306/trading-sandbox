"""Plain-English overviews of every agent spec, for the dashboard ("what is this strategy?").

`explain(spec)` turns a spec such as "dual_momentum:lookback_days=90,top_k=3" into a short
overview: what the strategy does with these exact settings (`rule`), the idea behind it,
when it tends to work and struggle, and what each setting given in the spec means.
"""
from __future__ import annotations

from typing import Any

from sandbox.agents import REGISTRY, make_agent
from sandbox.portfolio.base import WeightStrategy
from sandbox.portfolio.leverage import LeveragedStrategy

# Per registry key, plus "swarm" and "llm".
OVERVIEWS: dict[str, dict[str, str]] = {
    "buy_and_hold": {
        "title": "Buy and hold",
        "idea": "The baseline: spread the money equally across every asset on day one and never trade again.",
        "works": "Long bull markets; it pays almost nothing in costs.",
        "struggles": "Deep bear markets: it rides every crash all the way down.",
    },
    "random": {
        "title": "Random trader",
        "idea": "Buys and sells on coin flips. A sanity check: any real strategy should beat it.",
        "works": "Never on purpose; it shows what luck alone looks like.",
        "struggles": "Pays trading costs for nothing.",
    },
    "sma_crossover": {
        "title": "Moving-average crossover",
        "idea": "Buys an asset when its short-term average price crosses above its long-term average, and sells "
                "when it crosses back below. A classic trend signal.",
        "works": "Long, steady trends.",
        "struggles": "Choppy sideways markets, where it keeps buying high and selling low (whipsaw).",
    },
    "mean_reversion": {
        "title": "Mean reversion (z-score)",
        "idea": "Buys an asset that has fallen unusually far below its recent average, betting it snaps back, "
                "and sells once it has recovered.",
        "works": "Range-bound markets that overreact and then settle.",
        "struggles": "Strong trends and crashes, where cheap keeps getting cheaper.",
    },
    "dual_momentum": {
        "title": "Dual momentum (recent winners)",
        "idea": "Holds the recent winners: ranks assets by their return over a lookback period and holds the best "
                "few, but only if they actually went up (otherwise cash). 'Relative' momentum picks the leaders; "
                "'absolute' momentum keeps it out of falling markets.",
        "works": "Markets where leaders keep leading for months, e.g. sector rotations and crypto bull runs.",
        "struggles": "Sharp reversals, and short lookbacks that trade a lot and pay heavy costs.",
    },
    "inverse_vol": {
        "title": "Inverse volatility",
        "idea": "Holds everything, but puts more money in calmer assets and less in wilder ones, so no single "
                "volatile asset dominates the risk.",
        "works": "Mixed portfolios (stocks, bonds, gold) where some assets are much calmer than others.",
        "struggles": "When every asset falls together; it never goes to cash.",
    },
    "sma_trend": {
        "title": "Trend filter (moving averages)",
        "idea": "Holds each asset only while its short-term average is above its long-term average (an uptrend), "
                "otherwise keeps that share in cash. 50/200 days is the famous 'golden cross' setting.",
        "works": "Avoiding long bear markets; it usually cuts the worst falls a lot.",
        "struggles": "Choppy markets and sharp V-shaped recoveries, where it gets back in late.",
    },
    "rsi_reversion": {
        "title": "RSI dip buyer",
        "idea": "Buys an asset when its RSI (a 0-100 momentum gauge) says it is oversold, and sells when it "
                "says it has recovered.",
        "works": "Assets that oscillate in a range.",
        "struggles": "Persistent downtrends, where 'oversold' can last for months.",
    },
    "bollinger_reversion": {
        "title": "Bollinger band dip buyer",
        "idea": "Buys an asset when it closes below its lower Bollinger band (unusually low versus its recent "
                "range) and sells when it is back at the middle.",
        "works": "Calm, range-bound markets.",
        "struggles": "Breakdowns and crashes, where the price keeps falling through the band.",
    },
    "macd_trend": {
        "title": "MACD trend",
        "idea": "Holds an asset while its MACD line (the gap between a fast and a slow average) is above its "
                "signal line, meaning momentum is rising.",
        "works": "Medium-term trends.",
        "struggles": "Sideways markets; its signals flip often and costs add up.",
    },
    "risk_parity": {
        "title": "Risk parity",
        "idea": "Holds every asset, sized so each one contributes the same amount of risk, taking into account "
                "how they move together. Popular with big funds for diversified portfolios.",
        "works": "Diversified mixes of stocks, bonds and commodities; smoother returns.",
        "struggles": "When everything falls together, and in all-crypto baskets where everything is correlated.",
    },
    "vol_target_trend": {
        "title": "Trend filter sized by volatility",
        "idea": "The trend filter, plus a risk dial: it scales total exposure up or down so the portfolio's "
                "expected yearly swings stay near a target (e.g. 20%), holding more cash when markets get wild.",
        "works": "Cutting drawdowns in turbulent periods while staying invested in calm uptrends.",
        "struggles": "Fast rebounds after a crash, when it is still holding cash because volatility is high.",
    },
    "btc_regime": {
        "title": "Bitcoin trend switch",
        "idea": "Uses Bitcoin (or the first asset, e.g. SPY) as the market's health check. While it is above its "
                "200-day average, holds it plus a few altcoins that are in their own uptrend; when it drops "
                "below, goes fully to cash. Altcoins usually fall hardest when Bitcoin turns down.",
        "works": "Crypto's boom-and-bust cycles: it rides bull markets and sits out most bear markets.",
        "struggles": "Choppy markets around the 200-day average, and quick crashes before the switch flips.",
    },
    "alt_season": {
        "title": "Altcoin-season rotation",
        "idea": "Measures whether most altcoins are beating Bitcoin over the last 90 days (an 'altcoin season'). "
                "If so, holds the strongest altcoins; if not, holds Bitcoin. Optionally goes to cash when "
                "Bitcoin itself is in a downtrend.",
        "works": "Markets with clear rotations between Bitcoin and altcoins, like 2019-2021.",
        "struggles": "Periods where Bitcoin dominates for years (2023 onwards), and short-lived alt rallies.",
    },
    "xs_momentum": {
        "title": "Cross-sectional momentum (top performers)",
        "idea": "Once a week, ranks the most-traded coins by their return over the past few weeks and holds the "
                "top few, with calmer coins getting bigger slices. One of the best-documented effects in crypto "
                "research.",
        "works": "Trending markets where the strongest coins keep running for weeks.",
        "struggles": "Sharp reversals, when last month's winners crash first; it held up poorly after 2023.",
    },
    "breakout": {
        "title": "Breakout (Donchian channel)",
        "idea": "Buys a coin when it closes at a new multi-week high and sells when it closes at a new "
                "multi-week low, holding a few at a time. The 'turtle traders' rule.",
        "works": "Big, sustained moves: it never misses a major trend.",
        "struggles": "False breakouts in sideways markets, which cause many small losses.",
    },
    "levered_trend": {
        "title": "Leveraged trend",
        "idea": "Bets on Bitcoin's direction with leverage: long while it is above its 200-day average, short "
                "while below, sized so the position's yearly swings stay near a target. Calm uptrends get up "
                "to 2x leverage; wild markets get less than 1x. Positions are perpetual futures, so they pay "
                "or earn funding.",
        "works": "Long, persistent trends in either direction, including bear markets (via the short side).",
        "struggles": "Choppy markets around the average, where it flips between long and short and pays costs.",
    },
    "pairs": {
        "title": "Pairs trading",
        "idea": "Statistical arbitrage: tracks how each big altcoin usually moves relative to Bitcoin. When the "
                "gap stretches unusually far (2 standard deviations), it shorts the expensive side and buys "
                "the cheap one, betting the gap closes. Market-neutral: it doesn't care whether crypto goes "
                "up or down.",
        "works": "Coins that stay tied to Bitcoin and keep snapping back to their usual relationship.",
        "struggles": "When a coin breaks away for good (a collapse or a long rally), so the gap never closes; "
                     "the stop exits those trades at a loss.",
    },
    "hedged_momentum": {
        "title": "Hedged altcoin momentum",
        "idea": "Buys the strongest altcoins of the last few weeks and shorts just enough Bitcoin to cancel out "
                "the market's overall move. What's left is a bet that the leaders keep beating Bitcoin, "
                "whether crypto rises or falls.",
        "works": "Altcoin seasons and strong rotations, even in falling markets.",
        "struggles": "Bitcoin-led periods where altcoins lag, and sharp reversals of the leaders.",
    },
    "leveraged_hold": {
        "title": "Leveraged buy and hold",
        "idea": "Holds the first asset (e.g. SPY) at a fixed multiple, like 2x, using borrowed money, and tops up or "
                "trims the position as it drifts. The do-it-yourself alternative to a leveraged ETF such as SSO: "
                "it pays margin interest instead of the ETF's fees, and rebalances less often, so it decays less in "
                "choppy markets.",
        "works": "Long, steady bull markets, where leverage multiplies the gains.",
        "struggles": "Crashes (a 50% fall at 2x wipes the account out) and high interest rates.",
    },
    "basis_trade": {
        "title": "Basis trade (cash and carry)",
        "idea": "Buys a coin on spot and shorts the same amount of its perpetual future. The two legs cancel out "
                "price moves, so it doesn't care where the market goes; it earns the funding that leveraged "
                "longs pay shorts, which is positive most of the time. One of the classic crypto quant trades. "
                "It only holds coins whose recent funding is worth at least 5% a year, otherwise it waits in cash.",
        "works": "Bull markets, when traders pay high funding to hold leveraged longs.",
        "struggles": "Quiet or bearish markets with low or negative funding, and the price gap between spot and "
                     "futures moving against it (not modelled here: futures are priced at spot).",
    },
    "news_trader": {
        "title": "AI news trader",
        "idea": "Acts on the research analyst: an AI that reads crypto news, exchange announcements, sentiment, "
                "funding and flows every few hours and writes predictions (coin, long or short, conviction, "
                "horizon, catalyst, what would prove it wrong). This agent sizes each idea by its conviction, "
                "holds it until its horizon ends, and drops it if the price moves 8% against it. Both count from when "
                "the analyst started its run, so a call written late is held for less time, and its stop is "
                "measured from the price the analyst saw, not the price the trade opened at.",
        "works": "Live, on markets moved by news the analyst catches early.",
        "struggles": "News that is already priced in, and confident-sounding but wrong reasoning. It can only be "
                     "judged going forward: the scorekeeper grades every prediction.",
    },
    "swarm": {
        "title": "Swarm",
        "idea": "A team of strategies (the specialists) managed by an allocator. Each specialist keeps a "
                "simulated track record; the allocator decides how much of the money each one manages, and "
                "their wishes are netted into one portfolio.",
        "works": "Spreading risk across different styles, so no single strategy's bad patch sinks everything.",
        "struggles": "Chasing whichever specialist did best lately (the momentum allocator) has often backfired.",
    },
    "llm": {
        "title": "AI trader",
        "idea": "An LLM (Claude, Groq, Mistral or Gemini) reads a summary of recent prices and the portfolio "
                "and chooses target weights itself, at each decision point. Asset names and prices are hidden "
                "so it can't use what it remembers about the past.",
        "works": "As an experiment in judgement-based trading; results depend heavily on the model.",
        "struggles": "Backtests can flatter it if it recognises the period, and free tiers limit how often it can run.",
    },
}

# What each setting in a spec means.
PARAM_HELP: dict[str, str] = {
    "lookback_days": "days of history used to measure returns or volatility",
    "top_k": "how many assets (or specialists) it holds at most",
    "fast_days": "length of the short-term average, in days",
    "slow_days": "length of the long-term average, in days",
    "signal_days": "length of the MACD signal line, in days",
    "period_days": "RSI length, in days",
    "entry": "buy when the indicator falls below this",
    "exit": "sell when the indicator rises above this",
    "window_days": "length of the Bollinger window, in days",
    "n_std": "band width, in standard deviations",
    "fast": "short average length, in bars",
    "slow": "long average length, in bars",
    "window": "averaging window, in bars",
    "entry_z": "open a trade when the price (or a pair's gap) is this many standard deviations from normal",
    "exit_z": "close it once it is back within this many standard deviations",
    "seed": "random seed (the same seed repeats the same trades)",
    "trade_prob": "chance of trading each asset on each bar",
    "trend_days": "length of the anchor's trend average, in days",
    "anchor_weight": "share kept in the anchor (Bitcoin or SPY) in an uptrend",
    "momentum_days": "days of return used to rank assets",
    "alt_trend_days": "an asset must be above its average of this many days",
    "universe_size": "only the this-many most traded assets are considered",
    "season_days": "days over which assets are compared with the anchor",
    "threshold": "share of assets that must beat the anchor to count as an altcoin season",
    "skip_days": "most recent days left out of the ranking",
    "hold_days": "days between re-rankings",
    "vol_days": "days used to measure volatility",
    "inverse_vol": "1 = calmer picks get bigger slices, 0 = equal slices",
    "entry_days": "buy on a new high of this many days",
    "exit_days": "sell on a new low of this many days",
    "max_positions": "most assets held at once",
    "rebalance_every": "bars between checks for new targets",
    "min_trade": "skip trades smaller than this share of the portfolio",
    "max_turnover": "yearly trading budget, as a multiple of the portfolio",
    "target_vol": "yearly volatility to aim for (0.2 = 20%)",
    "vol_lookback_days": "days used to estimate volatility for the target",
    "risk_parity": "1 = size holdings so each adds equal risk",
    "risk_lookback_days": "days used to estimate risk for risk parity",
    "max_weight": "largest share any one asset may have",
    "max_drawdown": "go to cash after the portfolio falls this much from its peak",
    "cooldown_days": "days in cash after the drawdown limit is hit",
    "regime_days": "hold cash while the first asset (Bitcoin or SPY) is below its average of this many days",
    "allocator": "how money is split between specialists: equal, momentum (recent best) or llm (an AI)",
    "allocate_every_days": "days between allocator decisions",
    "max_specialist": "largest share of the money any one specialist may manage",
    "max_calls": "most AI calls allowed in the run",
    "brief": "1 = the AI also gets the market research briefing (regime, breadth, altcoin season)",
    "decide_every": "bars between AI decisions",
    "warmup_days": "days the AI waits before its first decision",
    "rebalance_threshold": "skip trades smaller than this share of the portfolio",
    "anonymize": "1 = hide asset names and price levels from the AI",
    "max_leverage": "largest total exposure, longs plus shorts, as a multiple of the portfolio (2 = 2x)",
    "allow_short": "1 = short in downtrends, 0 = stay flat",
    "n_pairs": "how many coin/Bitcoin pairs it watches",
    "stop_z": "close a pair trade if the gap stretches beyond this many standard deviations",
    "beta_days": "days used to measure how much each coin moves with Bitcoin",
    "long_exposure": "total size of the longs, as a multiple of the portfolio",
    "short_losers": "1 = also short the weakest coins",
    "n_assets": "how many coins it carries at once",
    "leverage": "multiple of the portfolio held, e.g. 2 = 2x",
    "max_per_idea": "largest share of the portfolio one prediction can move (scaled by conviction/10)",
    "min_conviction": "ignore predictions below this conviction (1-10)",
    "stop_loss": "drop an idea once the price moves this much against it (0.08 = 8%)",
    "cost_rate": "trading cost assumed when sizing orders (the run sets it from its fees and slippage)",
    "min_apr": "enter a coin when its recent funding is worth at least this a year (0.05 = 5%)",
    "exit_apr": "leave a coin when its recent funding drops below this a year",
}

# Settings that mean something different for one agent than for the strategies in PARAM_HELP.
AGENT_PARAM_HELP: dict[str, dict[str, str]] = {
    "news_trader": {
        "allow_short": "1 = follow the analyst's short calls too, 0 = long only: skip short calls and hold cash",
    },
}

_ALLOCATORS = {
    "equal": "every specialist manages an equal share",
    "momentum": "the specialists with the best recent risk-adjusted record get the money",
    "llm": "an AI reads each specialist's record and the market, and decides the split",
    "claude": "an AI reads each specialist's record and the market, and decides the split",
}


def explain(spec: str) -> dict[str, Any]:
    """An overview of one agent spec. Raises ValueError for an unknown or malformed spec."""
    key, _, param_text = spec.strip().partition(":")
    key = key.strip()
    params = _params(param_text, spec)
    if key in ("swarm", "llm"):
        base = OVERVIEWS[key]
        if key == "swarm":
            kind = params.get("allocator", "equal").lower()
            if kind not in _ALLOCATORS:
                raise ValueError(f"unknown allocator {kind!r}")
            rule = f"Allocator: {kind} ({_ALLOCATORS[kind]})."
        else:
            rule = "Chooses target weights itself at each decision, within any risk limits set."
        return _out(spec, key, base, rule, params, kind="swarm" if key == "swarm" else "llm")
    if key not in REGISTRY:
        raise ValueError(f"unknown agent {key!r}")
    agent = make_agent(spec)  # validates the settings exactly as a run would
    if isinstance(agent, WeightStrategy):
        from sandbox.swarm.describe import describe  # imported here: the swarm imports the agents

        rule = _sentence(describe(agent)) + "".join(f" {x}" for x in _limits(agent))
    else:
        rule = " ".join((type(agent).__doc__ or "").split("\n\n")[0].split())
        if hasattr(agent, "describe_rule"):
            rule = agent.describe_rule()
        elif isinstance(agent, LeveragedStrategy):
            rule = _sentence(rule) + f" Total exposure is capped at {agent.max_leverage:g}x the portfolio."
    base = OVERVIEWS[key]
    variant = getattr(agent, "variant", None)
    if variant:
        base = {**base, "title": f"{base['title']} ({variant})"}
    return _out(spec, key, base, _sentence(rule), params, kind="strategy")


def _limits(agent: WeightStrategy) -> list[str]:
    """Risk add-ons the base description doesn't already cover, one sentence each."""
    from sandbox.portfolio import risk

    out = []
    for o in agent.overlays:
        if isinstance(o, risk.RegimeFilter):
            out.append(f"Holds cash while the first asset (Bitcoin or SPY) is below its {o.trend_days}-day average.")
        elif isinstance(o, risk.DrawdownBreaker):
            out.append(f"Goes to cash for {o.cooldown_days:g} days after a {o.max_drawdown:.0%} fall from its peak.")
        elif isinstance(o, risk.PositionCap):
            out.append(f"No asset above {o.max_weight:.0%} of the portfolio.")
        elif isinstance(o, risk.VolTarget) and type(agent).__name__ != "VolTargetTrend":
            out.append(f"Total exposure is scaled toward {o.target_vol:.0%} yearly volatility.")
        elif isinstance(o, risk.RiskParity) and type(agent).__name__ != "RiskParity":
            out.append("Holdings are sized so each adds equal risk.")
    return out


def _out(spec, key, base, rule, params, kind) -> dict[str, Any]:
    return {
        "spec": spec, "key": key, "kind": kind, "title": base["title"], "rule": rule,
        "idea": base["idea"], "works": base["works"], "struggles": base["struggles"],
        "settings": [{"name": k, "value": v, "help": AGENT_PARAM_HELP.get(key, {}).get(k) or PARAM_HELP.get(k, "")}
                     for k, v in params.items()],
    }


def _params(text: str, spec: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in filter(None, (p.strip() for p in text.split(","))):
        name, sep, value = (x.strip() for x in item.partition("="))
        if not sep or not name or not value:
            raise ValueError(f"malformed parameter {item!r} in {spec!r}")
        out[name] = value
    return out


def _sentence(text: str) -> str:
    text = text.strip()
    return text if text.endswith(".") else text + "."
