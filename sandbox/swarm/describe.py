"""One-line plain descriptions of the weight strategies, for reports and prompts."""
from __future__ import annotations

from sandbox.portfolio.base import WeightStrategy
from sandbox.portfolio.risk import RiskParity, VolTarget

# Per class name; fields are filled from the instance's attributes (see `describe`).
DESCRIPTIONS: dict[str, str] = {
    "DualMomentum": (
        "Holds the {top_k} best performers over {lookback_days} days at 1/{top_k} each, "
        "only if their return is positive"
    ),
    "InverseVol": "Holds every asset, weighted by 1 / its daily volatility over {lookback_days} days",
    "SMATrend": "Holds each asset at 1/N while its {fast_days}-day average is above its {slow_days}-day average",
    "VolTargetTrend": (
        "Holds each asset at 1/N while its {fast_days}-day average is above its {slow_days}-day average, "
        "with total exposure scaled toward {target_vol:.0%} yearly volatility"
    ),
    "MACDTrend": (
        "Holds each asset at 1/N while its MACD({fast_days}, {slow_days}) line is above "
        "its {signal_days}-day signal line"
    ),
    "RSIReversion": (
        "Buys an asset at 1/N when its {period_days}-day RSI drops below {entry:g} "
        "and holds it until the RSI rises above {exit:g}"
    ),
    "BollingerReversion": (
        "Buys an asset at 1/N when it closes below its lower {window_days}-day Bollinger band "
        "({n_std:g} standard deviations) and holds it until it closes above the middle band"
    ),
    "BTCRegime": (
        "While the first asset (the anchor, e.g. Bitcoin) is above its {trend_days}-day average, holds it at "
        "{anchor_weight:.0%} or more plus up to {top_k} other assets in a {momentum_days}-day uptrend; "
        "cash when the anchor is below that average"
    ),
    "AltSeason": (
        "Holds the {top_k} assets that beat the first asset (the anchor, e.g. Bitcoin) most over {season_days} days "
        "when at least {threshold:.0%} of them beat it; otherwise holds the anchor"
    ),
    "CrossSectionalMomentum": (
        "Every {hold_days} days, holds the {top_k} best performers over {lookback_days} days among the "
        "{universe_size} most traded assets, only if their return is positive"
    ),
    "DonchianBreakout": (
        "Buys an asset when it closes at a new {entry_days}-day high and sells it on a new {exit_days}-day low, "
        "holding up to {max_positions} at a time"
    ),
    "RiskParity": (
        "Holds every asset, sized so each contributes an equal share of risk over {risk_lookback_days} days"
    ),
}


def describe(specialist: WeightStrategy) -> str:
    """A one-line description of `specialist`'s rule with its parameters filled in.

    Uses DESCRIPTIONS by class name, with fields from the instance's attributes plus
    `target_vol` (from its VolTarget overlay) and `risk_lookback_days` (from its RiskParity
    overlay). Other classes get the first line of their docstring, or the class name.
    """
    cls = type(specialist)
    template = DESCRIPTIONS.get(cls.__name__)
    if template is None:
        doc = (cls.__doc__ or "").strip()
        return doc.splitlines()[0] if doc else cls.__name__
    fields = dict(vars(specialist))
    for overlay in specialist.overlays:
        if isinstance(overlay, VolTarget):
            fields["target_vol"] = overlay.target_vol
        elif isinstance(overlay, RiskParity):
            fields["risk_lookback_days"] = overlay.lookback_days
    return template.format(**fields)
