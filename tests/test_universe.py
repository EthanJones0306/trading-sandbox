"""Universe runs: symbols that list and delist at different times, on the first symbol's clock."""
import json

import pytest

from sandbox.cli import main
from sandbox.data import CandleStore, load_universe, parse_date
from sandbox.replay import Simulation, run_backtest
from sandbox.types import Agent, Candle, CostModel, FillKind, MarketOrder, Side

D = 86_400_000
T0 = parse_date("2024-01-01")
FREE = CostModel(fee_bps=0, slippage_bps=0)


def bars(symbol, prices, start_day=0, volume=1000.0):
    return [Candle(symbol, T0 + (start_day + i) * D, p, p * 1.01, p * 0.99, p, volume) for i, p in enumerate(prices)]


def padded(symbol, prices, first, n):
    """`symbol` really trading on days first..first+len-1 of an n-day clock (flat placeholders elsewhere)."""
    real = bars(symbol, prices, first)
    out, mask = [], []
    for day in range(n):
        if first <= day < first + len(prices):
            out.append(real[day - first])
            mask.append(True)
        else:
            p = prices[0] if day < first else prices[-1]
            out.append(Candle(symbol, T0 + day * D, p, p, p, p, 0.0))
            mask.append(False)
    return out, mask


class Probe(Agent):
    """Records what it sees; places scripted orders {bar index: [orders]}."""

    def __init__(self, script=None):
        super().__init__("Probe")
        self.script = script or {}
        self.seen, self.fills, self.rejects, self.i = [], [], [], -1

    def decide(self, market, portfolio):
        self.i += 1
        self.seen.append((market.symbols, {s: len(market.history(s)) for s in market.symbols}))
        return self.script.get(self.i, [])

    def on_fill(self, fill):
        self.fills.append(fill)

    def on_reject(self, rejection):
        self.rejects.append(rejection)


def universe(n=10, b_first=3, b_len=None):
    a = bars("A", [100.0 + i for i in range(n)])
    b, b_mask = padded("B", [10.0 + i for i in range(b_len or n - b_first)], b_first, n)
    return {"A": a, "B": b}, {"A": [True] * n, "B": b_mask}


def test_symbols_join_after_their_seasoning_with_history_from_listing():
    candles, listed = universe()
    probe = Probe()
    sim = Simulation(candles, [probe], bars_per_year=365, cost=FREE, listed=listed, min_history_bars=2)
    sim.run()
    symbols = [s for s, _ in probe.seen]
    assert symbols[:5] == [("A",)] * 5 and symbols[5] == ("A", "B")  # listed day 3, visible 2 bars later
    assert probe.seen[5][1] == {"A": 6, "B": 3}  # B's history starts at its first real bar


def test_orders_on_a_symbol_that_is_not_trading_are_rejected():
    candles, listed = universe()
    probe = Probe({0: [MarketOrder("B", Side.BUY, 1.0)]})
    Simulation(candles, [probe], bars_per_year=365, cost=FREE, listed=listed).run()
    assert [r.reason for r in probe.rejects] == ["B is not trading yet"] and probe.fills == []


def test_holdings_are_sold_at_the_last_close_after_a_delisting():
    candles, listed = universe(n=10, b_first=0, b_len=6)  # B trades days 0-5, then stops
    probe = Probe({1: [MarketOrder("B", Side.BUY, 2.0)], 7: [MarketOrder("B", Side.BUY, 1.0)]})
    cost = CostModel(fee_bps=10, slippage_bps=0)
    sim = Simulation(candles, [probe], bars_per_year=365, cost=cost, listed=listed)
    sim.run()
    buy, sell = probe.fills
    assert buy.kind == FillKind.SPOT_BUY and buy.time == T0 + 2 * D
    assert sell.kind == FillKind.SPOT_SELL and sell.time == T0 + 6 * D  # first bar after the last real one
    assert sell.quantity == 2.0 and sell.price == pytest.approx(15.0)  # B's last close
    assert sell.fee == pytest.approx(2 * 15.0 * 0.001)
    assert "B" not in sim.accounts[0].holdings
    assert [s for s, _ in probe.seen[6:]] == [("A",)] * 4  # gone from the market
    assert [r.reason for r in probe.rejects] == ["B has stopped trading (delisted)"]


def test_universe_runs_benchmark_the_first_symbol_and_cannot_append():
    candles, listed = universe()
    result = run_backtest(candles, [Probe()], bars_per_year=365, listed=listed)
    assert result.benchmark_symbol == "A"
    sim = Simulation(candles, [Probe()], bars_per_year=365, listed=listed)
    with pytest.raises(ValueError, match="universe"):
        sim.append({"A": candles["A"][-1], "B": candles["B"][-1]})


@pytest.mark.parametrize("change, message", [
    (lambda l: l.update(A=[False] + l["A"][1:]), "sets the clock"),
    (lambda l: l.update(B=l["B"][:-1]), "one entry per bar"),
    (lambda l: l.update(B=[False] * len(l["B"])), "no real bars"),
    (lambda l: l.pop("B"), "one entry per symbol"),
])
def test_bad_listed_masks_are_refused(change, message):
    candles, listed = universe()
    change(listed)
    with pytest.raises(ValueError, match=message):
        Simulation(candles, [Probe()], bars_per_year=365, listed=listed)


def test_split_scores_both_sides():
    candles, listed = universe(n=20)
    result = run_backtest(candles, [Probe({0: [MarketOrder("A", Side.BUY, 10.0)]})], bars_per_year=365,
                          listed=listed, split_time=T0 + 10 * D)
    seg = result.segments
    assert seg["split_time"] == T0 + 10 * D
    assert seg["in_sample"]["end_time"] == T0 + 9 * D and seg["out_of_sample"]["start_time"] == T0 + 9 * D
    ins, out = seg["in_sample"]["agents"]["Probe"], seg["out_of_sample"]["agents"]["Probe"]
    assert ins["n_trades"] == 1 and out["n_trades"] == 0
    total = result.agents[0].metrics.total_return
    assert (1 + ins["total_return"]) * (1 + out["total_return"]) - 1 == pytest.approx(total)
    assert "segments" in result.to_dict()
    assert "segments" not in run_backtest(candles, [Probe()], bars_per_year=365, listed=listed).to_dict()


# --- loading ---------------------------------------------------------------------

@pytest.fixture
def store(tmp_path):
    with CandleStore(tmp_path / "m.db") as s:
        s.upsert("1d", bars("BTCUSDT", [100.0 + i for i in range(40)]))
        s.upsert("1d", bars("NEWUSDT", [5.0 + i for i in range(30)], start_day=10))
        # Trades days 0-2, then 12 days of nothing, then a different token re-uses the ticker.
        s.upsert("1d", bars("OLDUSDT", [9.0, 8.0, 7.0], 0) + bars("OLDUSDT", [500.0] * 5, 15))
        s.upsert("1d", bars("ELSEUSDT", [1.0] * 5, 100))  # outside the range
        yield s


def test_load_universe_pads_late_listings_and_ends_lives_at_long_gaps(store):
    candles, listed, notes = load_universe(store, ["BTCUSDT", "NEWUSDT", "OLDUSDT", "ELSEUSDT"], "1d",
                                           T0, T0 + 40 * D)
    assert list(candles) == ["BTCUSDT", "NEWUSDT", "OLDUSDT"]
    assert all(len(c) == 40 for c in candles.values())
    assert listed["NEWUSDT"] == [False] * 10 + [True] * 30
    assert candles["NEWUSDT"][0].close == 5.0 and candles["NEWUSDT"][0].volume == 0.0  # placeholder at first open
    assert listed["OLDUSDT"] == [True] * 3 + [False] * 37
    assert {c.close for c in candles["OLDUSDT"][3:]} == {7.0}  # flat at the last real close, never 500
    assert any("OLDUSDT: stops after" in n for n in notes) and any("ELSEUSDT: no 1d data" in n for n in notes)


def test_load_universe_needs_the_clock_symbol(store):
    with pytest.raises(ValueError, match="sets the clock"):
        load_universe(store, ["NOPEUSDT", "BTCUSDT"], "1d")


def test_cli_universe_run_with_split(tmp_path, capsys, store):
    store.close()
    out = tmp_path / "r.json"
    code = main(["run", "--universe", "--symbols", "BTCUSDT", "NEWUSDT", "OLDUSDT", "--interval", "1d",
                 "--start", "2024-01-06", "--end", "2024-02-10", "--warmup-days", "5", "--min-history-days", "3",
                 "--split", "2024-01-25", "--fee-bps", "0", "--slippage-bps", "0", "--db", str(tmp_path / "m.db"),
                 "--agents", "buy_and_hold", "dual_momentum:lookback_days=3,top_k=1", "--out", str(out)])
    assert code == 0
    printed = capsys.readouterr().out
    assert "universe: OLDUSDT: stops after 2024-01-03" in printed
    assert "In-sample 2024-01-06 to 2024-01-24 | out-of-sample 2024-01-25 to" in printed
    assert "benchmark (hold BTCUSDT)" in printed
    saved = json.loads(out.read_text())
    assert saved["run"]["universe"] == {"min_history_days": 3.0} and saved["run"]["split"] == "2024-01-25"
    momentum = next(a for a in saved["agents"] if a["name"].startswith("DualMomentum"))
    assert {f["symbol"] for f in momentum["fills"]} <= {"BTCUSDT", "NEWUSDT"} and momentum["errors"] == []


def test_cli_split_outside_the_run_is_an_error(tmp_path, capsys, store):
    store.close()
    code = main(["run", "--symbols", "BTCUSDT", "--interval", "1d", "--start", "2024-01-02", "--end", "2024-01-30",
                 "--split", "2025-01-01", "--db", str(tmp_path / "m.db"), "--agents", "buy_and_hold"])
    assert code == 2 and "--split must fall inside" in capsys.readouterr().err


def test_swarm_drops_a_kept_target_in_a_delisted_symbol():
    from sandbox.portfolio.base import WeightStrategy
    from sandbox.swarm import EqualAllocator, Swarm

    class PickOnce(WeightStrategy):
        """Wants all of B once, then keeps that target (returns None) forever."""

        def reset(self):
            self.done = False

        def target_weights(self, ctx):
            if self.done or "B" not in ctx.market.symbols:
                return None
            self.done = True
            return {"B": 1.0}

    candles = {"A": bars("A", [100.0] * 12)}
    candles["B"], b_mask = padded("B", [10.0] * 6, 0, 12)  # B stops after day 5
    listed = {"A": [True] * 12, "B": b_mask}
    swarm = Swarm([PickOnce(rebalance_every=1)], EqualAllocator(), rebalance_every=1)
    result = run_backtest(candles, [swarm], bars_per_year=365, cost=FREE, listed=listed).agents[0]
    assert result.errors == []
    assert "B" not in swarm._targets[0] and "B" not in swarm.books[0].weights  # that share is cash now
    sells = [f for f in result.fills if f.kind == FillKind.SPOT_SELL]
    assert len(sells) == 1 and sells[0].symbol == "B" and sells[0].time == T0 + 6 * D
