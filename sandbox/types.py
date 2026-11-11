"""Shared types for the trading sandbox. Every other module builds on these.

Timing contract (the replay runner enforces it):
  * Agents decide after bar t has CLOSED, seeing only bars 0..t.
  * Their orders fill at the OPEN of bar t+1, adjusted for slippage and fees.
  * Leveraged positions are checked for liquidation against each bar's high/low.
  * Equity is marked to market at each bar's close.

All times are integers: milliseconds since the Unix epoch, UTC.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from typing import Mapping, Protocol, Sequence, Union


# --- Market data -----------------------------------------------------------

@dataclass(frozen=True)
class Candle:
    symbol: str
    open_time: int  # ms, UTC, start of the bar
    open: float
    high: float
    low: float
    close: float
    volume: float


# --- Orders ----------------------------------------------------------------

class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"


class Direction(str, Enum):
    LONG = "long"
    SHORT = "short"


@dataclass(frozen=True)
class MarketOrder:
    """Spot order. Long-only: you cannot sell more than you hold."""
    symbol: str
    side: Side
    quantity: float  # units of the asset, must be > 0


@dataclass(frozen=True)
class OpenPosition:
    """Open an isolated leveraged position.

    `margin` is the cash put up. Position size (notional) = margin * leverage.
    """
    symbol: str
    direction: Direction
    margin: float  # must be > 0
    leverage: float = 2.0  # must be >= 1
    # Optional: open exactly this many units instead; the margin is then quantity x fill price /
    # leverage (e.g. to hedge a spot holding unit for unit). `margin` is ignored when it is set.
    quantity: float | None = None


@dataclass(frozen=True)
class ClosePosition:
    """Close a leveraged position: all of it, or `quantity` units of it (a partial close)."""
    position_id: int
    quantity: float | None = None


Order = Union[MarketOrder, OpenPosition, ClosePosition]


# --- Execution results -----------------------------------------------------

class FillKind(str, Enum):
    SPOT_BUY = "spot_buy"
    SPOT_SELL = "spot_sell"
    OPEN_LONG = "open_long"
    OPEN_SHORT = "open_short"
    CLOSE_LONG = "close_long"
    CLOSE_SHORT = "close_short"
    LIQUIDATION = "liquidation"


@dataclass(frozen=True)
class Fill:
    time: int
    kind: FillKind
    symbol: str
    quantity: float  # units of the asset
    price: float  # execution price after slippage (liquidation price for LIQUIDATION)
    fee: float  # cash paid in fees for this fill
    # P&L before fees for SPOT_SELL / CLOSE_* / LIQUIDATION; 0.0 for buys and opens.
    # Spot sells measure against average cost. A liquidation's realized_pnl is -margin.
    realized_pnl: float = 0.0
    position_id: int | None = None  # set for leveraged fills


@dataclass(frozen=True)
class Rejection:
    time: int
    order: Order
    reason: str


@dataclass(frozen=True)
class CostModel:
    fee_bps: float = 10.0  # charged on notional, per fill (0.10% is a typical taker fee)
    slippage_bps: float = 5.0  # fill price moves against you by this much
    maintenance_rate: float = 0.004  # maintenance margin rate for liquidation price


# --- Portfolio state -------------------------------------------------------

@dataclass(frozen=True)
class SpotHolding:
    symbol: str
    quantity: float
    avg_price: float  # average cost per unit, including slippage, excluding fees


@dataclass(frozen=True)
class LeveragedPosition:
    id: int
    symbol: str
    direction: Direction
    quantity: float  # units of the asset
    entry_price: float
    leverage: float
    margin: float
    liquidation_price: float
    opened_at: int


@dataclass(frozen=True)
class PortfolioView:
    """Read-only snapshot handed to agents. Changing it does nothing."""
    cash: float
    holdings: Mapping[str, SpotHolding]
    positions: tuple[LeveragedPosition, ...]
    # cash + spot market value + sum over positions of max(0, margin + unrealized P&L),
    # all marked at the latest close.
    equity: float


# --- What agents see -------------------------------------------------------

class MarketSnapshot(Protocol):
    time: int  # open_time of the latest CLOSED bar
    symbols: tuple[str, ...]
    # The market's calendar when known (None otherwise): bars in a day (24 for hourly bars,
    # 1 for daily bars) and in a year (8760 for hourly crypto, ~252 for daily US stocks).
    bars_per_day: float | None
    bars_per_year: float | None

    def price(self, symbol: str) -> float:
        """Close of the latest closed bar."""
        ...

    def history(self, symbol: str, lookback: int | None = None) -> Sequence[Candle]:
        """Bars oldest-first, ending at the latest closed bar. Never includes the future.

        lookback=None returns every bar so far; otherwise at most `lookback` bars.
        """
        ...


class Agent(ABC):
    """Base class for every trading agent.

    The runner calls on_start once, then decide after every closed bar.
    on_fill / on_reject report what happened to the agent's orders.
    """

    def __init__(self, name: str | None = None):
        self.name = name or type(self).__name__
        # Why the latest decision traded, in plain words (optional). The runner logs it with
        # the orders it placed; agents set it while deciding.
        self.reason = ""

    def on_start(self, symbols: Sequence[str]) -> None:
        pass

    @abstractmethod
    def decide(self, market: MarketSnapshot, portfolio: PortfolioView) -> list[Order]:
        ...

    def on_fill(self, fill: Fill) -> None:
        pass

    def on_reject(self, rejection: Rejection) -> None:
        pass

    def summary(self) -> dict:
        """Extra JSON-friendly details for the results file (e.g. LLM usage). Optional."""
        return {}
