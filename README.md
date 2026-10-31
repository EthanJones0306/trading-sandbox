# Trading Sandbox

A deterministic replay sandbox for testing trading agents on historical crypto prices.
Every agent gets its own paper account and trades the exact same price history, with fees,
slippage and leverage liquidation, then lands on a leaderboard against an equal-weight
buy-and-hold benchmark.

The trading math (liquidation price, position P&L) comes from
[crypto_data_pipeline](../crypto_data_pipeline). Here it is a pure in-memory engine,
with no database or live API calls in the trading path.

## Quick start

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"

# No network needed: synthetic prices, all built-in agents
.venv/bin/python -m sandbox demo

# Real data: download hourly candles from Binance's public market-data API, then backtest
.venv/bin/python -m sandbox download --symbols BTCUSDT ETHUSDT SOLUSDT --interval 1h --start 2025-01-01 --end 2025-07-01
.venv/bin/python -m sandbox run --symbols BTCUSDT ETHUSDT SOLUSDT --interval 1h --start 2025-01-01 --end 2025-07-01 \
    --agents buy_and_hold random sma_crossover:fast=10,slow=30 mean_reversion --out results/h1-2025.json

.venv/bin/python -m pytest -q
```

## How a backtest runs

For every bar `i`, for each agent:

1. Orders the agent placed after bar `i-1` fill at bar `i`'s **open**, with slippage against you and a fee on notional.
2. Leveraged positions whose liquidation price falls inside bar `i`'s high/low are liquidated (margin lost).
3. Equity is marked at bar `i`'s **close**.
4. The agent sees bars `0..i` only and returns orders for bar `i+1`.

Agents can never see a bar before it has closed, and an order can never fill at a price that was
already known when it was placed. Each agent gets its own snapshot that holds only closed bars,
and the prices orders fill at are read-only, so agents can't affect each other. Agents' orders do
not move prices. If an agent raises an exception, it's recorded in that agent's results and the run continues.

Agents run in the same Python process as the runner, so code written to cheat on purpose (e.g. via
`gc` or frame inspection) could still reach the full data. That's fine for your own agents. LLM agents
only see what you put in their prompt. Run untrusted Python agents in a separate process.

**Benchmark:** equal-weight buy-and-hold of all symbols, with no fees, bought at the first bar's close.
Agents can first trade at the second bar's open and do pay costs, so the benchmark is slightly favoured.

**Win rate:** the share of closed trades (sells, position closes, liquidations) that made money after
both the entry and exit fees.

Defaults: 0.10% fee per fill, 0.05% slippage, 0.4% maintenance margin. Change them with `--fee-bps` / `--slippage-bps`.

## Layout

| Path | What it does |
|---|---|
| `sandbox/types.py` | Shared contract: candles, orders, fills, portfolio view, `Agent` base class |
| `sandbox/data/` | Binance downloader, SQLite candle store, synthetic price generator, timestamp alignment |
| `sandbox/engine/` | `Account` ledger and `Broker` (fills, fees, slippage, leverage, liquidation) |
| `sandbox/agents/` | Baselines: buy-and-hold, random, SMA crossover, mean reversion |
| `sandbox/metrics.py` | Return, CAGR, Sharpe, Sortino, max drawdown, win rate, exposure, benchmark |
| `sandbox/replay.py` | The runner that steps every agent through history |
| `sandbox/cli.py` | `python -m sandbox {download,run,demo,agents}` |

## Writing an agent

```python
from sandbox.types import Agent, MarketOrder, Side

class MyAgent(Agent):
    def decide(self, market, portfolio):
        closes = [c.close for c in market.history("BTCUSDT", lookback=24)]
        if len(closes) == 24 and closes[-1] > max(closes[:-1]) and "BTCUSDT" not in portfolio.holdings:
            qty = portfolio.cash * 0.5 / market.price("BTCUSDT")
            return [MarketOrder("BTCUSDT", Side.BUY, qty)]
        return []
```

Orders: `MarketOrder` (spot, long-only), `OpenPosition` (isolated leverage, long or short), `ClosePosition`.
Leave some cash for fees and slippage, or orders are rejected for insufficient funds.
Rejections reach `on_reject` and are listed in the results.

To use your agent from the CLI, add it to `REGISTRY` in `sandbox/agents/__init__.py`.

## Caveats

- **LLM agents and history:** language models already know roughly how BTC and ETH moved during their
  training period. Backtest LLM agents on data from after the model's training cutoff, or on
  synthetic or anonymized prices.
- **Overfitting:** tune parameters on one date range and judge them on a different one.
- Fills assume your order is too small to move the price; very large orders on thin markets would fill worse in reality.
