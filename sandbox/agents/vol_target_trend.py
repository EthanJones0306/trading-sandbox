"""SMA trend filter with total exposure scaled toward a yearly volatility target."""
from __future__ import annotations

from sandbox.agents.sma_trend import SMATrend


class VolTargetTrend(SMATrend):
    """SMATrend plus the volatility-target overlay.

    `target_vol` is a yearly fraction; 0.5 (50%) is roughly BTC's own volatility, so the
    portfolio de-risks when markets get wilder than that and never borrows to lever up.
    Keyword arguments go to WeightStrategy.
    """

    def __init__(self, fast_days: int = 20, slow_days: int = 50, target_vol: float = 0.5, **kwargs):
        super().__init__(fast_days, slow_days, target_vol=target_vol, **kwargs)
