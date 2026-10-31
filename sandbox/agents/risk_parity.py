"""Hold every symbol, sized so each contributes an equal share of portfolio risk."""
from __future__ import annotations

from sandbox.portfolio.base import Context, WeightStrategy


class RiskParity(WeightStrategy):
    """Fully invested across all symbols, reshaped by the risk-parity overlay.

    Without enough history for a covariance estimate the overlay leaves weights
    equal. Keyword arguments go to WeightStrategy (risk_lookback_days sets the window).
    """

    def __init__(self, risk_parity: bool = True, **kwargs):
        if not risk_parity:
            raise ValueError("RiskParity always uses the risk-parity overlay")
        super().__init__(risk_parity=True, **kwargs)

    def target_weights(self, ctx: Context) -> dict[str, float]:
        share = 1.0 / len(ctx.market.symbols)
        return {s: share for s in ctx.market.symbols}
