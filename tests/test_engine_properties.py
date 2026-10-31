"""Property tests: money is conserved, cash never goes negative, results are deterministic."""
import math
import random

import pytest

from sandbox.engine import Account, Broker
from sandbox.types import (
    Candle,
    ClosePosition,
    CostModel,
    Direction,
    FillKind,
    MarketOrder,
    OpenPosition,
    Side,
)

PRICES = {"BTC": 30_000.0, "ETH": 2_000.0, "DOGE": 0.07}
START = 10_000.0
FREE = CostModel(fee_bps=0, slippage_bps=0)


def flat_bar(symbol, price, t=0):
    return Candle(symbol, t, price, price, price, price, 1.0)


def random_order(rng: random.Random, acct: Account, prices):
    """A random order, valid or not. Leverage <= 20 so flat prices never liquidate."""
    symbol = rng.choice(sorted(prices))
    kind = rng.random()
    if kind < 0.3:
        qty = rng.uniform(0, 0.4) * acct.cash / prices[symbol]
        return MarketOrder(symbol, Side.BUY, rng.choice([qty, qty, qty, 0.0, -qty, math.nan]))
    if kind < 0.55:
        held = acct.holdings.get(symbol)
        qty = held.quantity if held else 1.0
        return MarketOrder(symbol, Side.SELL, rng.choice([qty, qty * rng.random(), qty * 2]))
    if kind < 0.8:
        margin = rng.uniform(0, 0.3) * acct.cash
        leverage = rng.choice([1, 2, 3.5, 10, 20, 0.5])
        return OpenPosition(symbol, rng.choice(list(Direction)), rng.choice([margin, margin, -1]), leverage)
    ids = sorted(acct.positions) + [999]
    return ClosePosition(rng.choice(ids))


def bar_for(order, acct, prices, t):
    """A flat bar for the order's symbol (BTC for closes of unknown ids, which get rejected)."""
    if isinstance(order, ClosePosition):
        position = acct.positions.get(order.position_id)
        symbol = position.symbol if position else "BTC"
    else:
        symbol = order.symbol
    return flat_bar(symbol, prices[symbol], t)


def run(seed, cost, steps=400):
    rng = random.Random(seed)
    acct, broker = Account("prop", START), Broker(cost)
    for t in range(steps):
        order = random_order(rng, acct, PRICES)
        broker.execute(acct, order, bar_for(order, acct, PRICES, t), t)
        assert acct.cash >= 0
        flat = {s: flat_bar(s, p, t) for s, p in PRICES.items()}
        assert broker.check_liquidations(acct, flat, t) == []
        yield acct


def slippage_loss(fill):
    """Cash lost to slippage on a fill, measured against the unchanged market price."""
    return fill.quantity * abs(fill.price - PRICES[fill.symbol])


@pytest.mark.parametrize("seed", range(20))
def test_zero_costs_never_create_or_destroy_money(seed):
    for acct in run(seed, FREE):
        assert acct.equity(PRICES) == pytest.approx(START, rel=1e-9)
    assert len(acct.fills) > 50 and len(acct.rejections) > 10  # the sequence did real work


@pytest.mark.parametrize("seed", range(20))
@pytest.mark.parametrize("cost", [CostModel(), CostModel(fee_bps=25, slippage_bps=15)])
def test_costs_explain_every_lost_dollar(seed, cost):
    for acct in run(seed, cost):
        assert all(f.kind is not FillKind.LIQUIDATION for f in acct.fills)
        fees = sum(f.fee for f in acct.fills)
        slip = sum(slippage_loss(f) for f in acct.fills)
        assert acct.equity(PRICES) == pytest.approx(START - fees - slip, rel=1e-9)
    assert fees > 0 and slip > 0


def test_buy_then_mark_at_same_price_keeps_equity():
    acct, broker = Account("a", START), Broker(FREE)
    broker.execute(acct, MarketOrder("BTC", Side.BUY, 0.2), flat_bar("BTC", 30_000), 0)
    assert acct.cash == START - 6_000
    assert acct.equity(PRICES) == START


@pytest.mark.parametrize("direction", list(Direction))
@pytest.mark.parametrize("leverage", [1, 3, 20])
def test_open_at_zero_cost_keeps_equity(direction, leverage):
    acct, broker = Account("a", START), Broker(FREE)
    broker.execute(acct, OpenPosition("ETH", direction, 1_000, leverage), flat_bar("ETH", 2_000), 0)
    assert acct.cash == START - 1_000
    assert acct.equity(PRICES) == pytest.approx(START)


def random_walk_run(seed, steps=300):
    """Random orders on moving prices with liquidation checks; returns the account."""
    rng = random.Random(seed)
    prices = dict(PRICES)
    acct, broker = Account("walk", START), Broker(CostModel())
    for t in range(steps):
        order = random_order(rng, acct, prices)
        broker.execute(acct, order, bar_for(order, acct, prices, t), t)
        bars = {}
        for symbol, p in prices.items():
            close = p * math.exp(rng.gauss(0, 0.03))
            bars[symbol] = Candle(symbol, t, p, max(p, close) * 1.01, min(p, close) * 0.99, close, 1.0)
            prices[symbol] = close
        broker.check_liquidations(acct, bars, t)
        assert acct.cash >= 0
        assert acct.equity(prices) >= 0
    return acct, prices


@pytest.mark.parametrize("seed", range(5))
def test_random_walk_keeps_cash_non_negative_and_is_deterministic(seed):
    a, prices_a = random_walk_run(seed)
    b, prices_b = random_walk_run(seed)
    assert a.fills == b.fills
    assert repr(a.rejections) == repr(b.rejections)  # repr: NaN orders never compare equal
    assert a.cash == b.cash and a.holdings == b.holdings and a.positions == b.positions
    assert a.equity(prices_a) == b.equity(prices_b)


def test_random_walk_exercises_liquidations():
    kinds = {f.kind for seed in range(5) for f in random_walk_run(seed)[0].fills}
    assert FillKind.LIQUIDATION in kinds
