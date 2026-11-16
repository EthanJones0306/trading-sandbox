# Is this ready for real money?

**No, and it should not be yet.** This is a paper-trading sandbox: it never places a real order, and
nothing in it can. This page is an honest list of what is solid, what is missing, and the order to
close the gaps in. It is an engineering assessment, not financial advice.

## What is already solid

| Area | State |
|---|---|
| **Accounting** | Cash, holdings, fees and equity reconcile to the cent when replayed independently from the trade ledger ([how-it-works.md](how-it-works.md#checking-the-numbers-yourself)) |
| **No look-ahead** | Agents decide at a bar's close and fill at the next open; live sessions only use closed bars |
| **Same code live and in backtests** | One engine. A live session replays to the same state after a restart |
| **Honest records** | Predictions, bets and manual trades are append-only, stamped with the price of the moment |
| **Decision logs** | Every trade carries the agent's reason and the numbers behind it |
| **Risk overlays** | Position caps, volatility targeting, drawdown breaker, regime filter, leverage caps, stop losses |
| **Tests** | About 1,230 Python tests and 68 dashboard tests; no test calls a real LLM or exchange |
| **Secrets** | Keys live in `.env`, never in the repository; the dashboard is local-only and gets only the key it needs |

## What is missing

### 1. Evidence that anything here has an edge

This is the gap that matters most, and code can't close it.

- On 2018–2026 crypto data, **no strategy beat holding Bitcoin out of sample** with statistical
  confidence. Two were reliably worse.
- The leveraged ETF results come from one long bull market.
- The news trader is ahead after about ten days, almost entirely from short calls in a falling
  market. That is one market condition and a handful of graded predictions.

A sensible bar before risking money: **at least 3–6 months of live paper results**, across rising
and falling markets, with enough independent trades or graded predictions (100+) to tell skill
from luck, and a result that still holds after realistic costs and a cash interest rate.

### 2. A connection to a real broker

The engine fills orders itself. Real trading needs an adapter that sends an agent's orders to a
broker and reads back what actually happened. The agents already speak in plain orders
(`MarketOrder`, `OpenPosition`, `ClosePosition`), so the seam is clean, but the adapter does not exist.

| Needed | Why |
|---|---|
| Order lifecycle | Real orders are accepted, partly filled, rejected or cancelled. The sandbox assumes instant full fills |
| Idempotency | A retry after a timeout must never send the same order twice |
| Reconciliation | Each cycle, compare what the system thinks it holds with what the broker says, and stop on a mismatch |
| Real fills | Record the broker's actual prices and fees, not the simulated ones |
| Market rules | Trading hours, minimum order sizes, price and quantity steps, short-sale and margin rules |

### 3. Safety controls

| Needed | Why |
|---|---|
| Kill switch | One command that cancels open orders, flattens positions and blocks new ones |
| Hard limits outside the agents | Max order size, max position, max daily loss, max orders per hour, enforced by a layer the agents can't override |
| LLM guardrails | An LLM's answer should only ever adjust weights inside those hard limits; a malformed or manipulated answer must mean "do nothing" |
| Alerts | A message to your phone when a session errors, an order is rejected, a limit trips or the system goes quiet. Today a failure is only visible on the dashboard: the research agent once failed silently for four days |
| Staleness checks | Refuse to trade on prices older than a bar |

### 4. Operations

- **An always-on machine.** The stack runs in Docker on a laptop that sleeps. Real trading needs a
  small server, automatic restarts, backups of `data/` and monitored logs.
- **Exchange-side stops.** Stops here act at bar closes. With real money, protective stops should
  rest at the broker so they work while the system is down.
- **A working LLM backup.** If the only LLM provider is rate-limited, LLM agents hold their last
  positions. That is safe on paper; with money it needs a deliberate policy.

### 5. Realistic costs

- **Spread and market impact,** measured from real fills rather than a fixed slippage figure.
- **Live margin interest and stock borrow fees** (backtests have them; live sessions don't).
- **Taxes and the broker's own fees.** Frequent trading creates many taxable events.
- **Data quality.** Free data is fine for research. Tiingo's free daily bars arrive after the close,
  and the free live quotes come from one exchange (IEX), not the whole market.

### 6. Legal

Trading your own money through a broker's API is generally allowed, but check the broker's terms on
automated trading and what applies where you live. Trading other people's money, or selling signals,
is regulated and a different undertaking entirely.

## A staged path

Each stage must pass before the next starts.

1. **Now: forward paper trading.** Keep the live sessions and the scorekeeper running. Do not change
   strategies mid-run; a new idea starts a new session. Aim for the evidence bar above.
2. **Broker paper account.** Build the broker adapter against a paper-trading API (for example
   Alpaca for US stocks and ETFs, or an exchange testnet for crypto). The broker's simulator sends
   back real order states, so the lifecycle, reconciliation and kill switch get tested without money.
   Run it beside the sandbox for a month and explain every difference.
3. **Tiny real money.** An amount you could lose entirely without caring, with hard limits and
   alerts on, one strategy, no leverage, no shorts. The goal is to measure real costs and find
   operational failures, not to make money.
4. **Scale slowly,** only while live results match what paper predicted.

## What would be built first

In order: the hard-limits layer and kill switch, alerts, the broker adapter against a paper API,
reconciliation, then live financing costs. None of it exists yet.
