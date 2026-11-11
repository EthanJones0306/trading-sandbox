"""Donchian channel breakout ("turtle"-style trend following) on daily closes."""
from __future__ import annotations

from sandbox.agents.indicators import check_window, recent_daily_closes
from sandbox.portfolio.base import Context, WeightStrategy, name
from sandbox.research import liquid_symbols


class DonchianBreakout(WeightStrategy):
    """Enters an asset when it closes above its highest close of the previous `entry_days`
    days, and exits when it closes below its lowest close of the previous `exit_days` days.

    Holds up to `max_positions` at once, each at 1/max_positions (the rest in cash). When more
    assets break out than there is room for, the strongest breakouts (furthest above their
    channel) go first. New entries come from the `universe_size` most traded symbols; a held
    asset is kept until its exit signal, or until it stops trading. Keyword arguments go to
    WeightStrategy.
    """

    def __init__(self, entry_days: int = 20, exit_days: int = 10, max_positions: int = 5,
                 universe_size: int = 20, **kwargs):
        for label, n in (("entry_days", entry_days), ("exit_days", exit_days),
                         ("max_positions", max_positions), ("universe_size", universe_size)):
            check_window(n, label=label)
        super().__init__(**kwargs)
        self.entry_days = entry_days
        self.exit_days = exit_days
        self.max_positions = max_positions
        self.universe_size = universe_size
        self.reset()

    def reset(self) -> None:
        self._held: list[str] = []  # in the order they were entered

    def target_weights(self, ctx: Context) -> dict[str, float] | None:
        market, per_day = ctx.market, ctx.bars_per_day
        trading = set(market.symbols)
        self._held = [s for s in self._held if s in trading]
        candidates = list(dict.fromkeys([*self._held, *liquid_symbols(market, per_day, self.universe_size)]))
        need = max(self.entry_days, self.exit_days) + 1
        entries: dict[str, float] = {}
        exits: list[str] = []
        seen = False
        for symbol in candidates:
            closes = recent_daily_closes(market, symbol, per_day, need)
            if len(closes) < need:
                continue  # listed too recently
            seen = True
            previous, close = closes[:-1], closes[-1]
            if symbol in self._held:
                if close < min(previous[-self.exit_days:]):
                    self._held.remove(symbol)
                    exits.append(f"{name(symbol)} closed at {close:,.6g}, a new {self.exit_days}-day low: selling")
            else:
                high = max(previous[-self.entry_days:])
                if close > high:
                    entries[symbol] = close / high - 1
        if not seen:
            return None
        room = self.max_positions - len(self._held)
        joined = sorted(entries, key=lambda s: (-entries[s], market.symbols.index(s)))[:max(0, room)]
        for symbol in joined:
            self._held.append(symbol)
        parts = exits + [f"{name(s)} broke {entries[s]:.1%} above its {self.entry_days}-day high: buying" for s in joined]
        skipped = len(entries) - len(joined)
        if skipped:
            parts.append(f"{skipped} other breakout(s) skipped: all {self.max_positions} slots taken")
        self.why = "; ".join(parts) + "." if parts else f"Holding {', '.join(name(s) for s in self._held) or 'nothing'}."
        share = 1.0 / self.max_positions
        return {s: share if s in self._held else 0.0 for s in market.symbols}
