# How it works, and how every number is calculated

This page explains the moving parts and the exact rules behind the results, so you can check them
yourself. [The audit command](#checking-the-numbers-yourself) recomputes any results file from raw
prices.

## The parts

```
 prices ──► candle store ──► engine (replay) ──► results JSON ──► dashboard
 Binance      SQLite          one bar at a time    results/*.json   http://127.0.0.1:8765
 Tiingo       data/market.db  per-agent accounts
                                   ▲
                                   │ orders
                               agents: rules, swarms, LLM agents, the news trader
                                   ▲
                                   │ predictions (journal)
                               research analyst ◄── news, sentiment, flows, prices
```

| Part | Where | What it does |
|---|---|---|
| Data | `sandbox/data/` | Downloads candles (Binance for crypto, Tiingo for US stocks and ETFs) into one SQLite file |
| Engine | `sandbox/engine/`, `sandbox/replay.py` | Steps through bars; fills orders; keeps each agent's cash, holdings and leveraged positions |
| Agents | `sandbox/agents/`, `sandbox/portfolio/`, `sandbox/swarm/` | Decide what to hold. Rule-based strategies, swarms of strategies, LLM agents |
| Live sessions | `sandbox/live/` | The same engine, fed each new bar as it closes. A restart replays the session exactly |
| Research | `sandbox/news/`, `sandbox/research/` | An LLM analyst writes predictions every 6 hours; a scorekeeper grades them. A Claude shadow analyst answers the same briefings for a paired comparison ([trial](claude-trial.md)) |
| Polymarket | `sandbox/polymarket/` | Paper bets on crypto price markets, priced with a volatility model |
| Your trades | `sandbox/manual/` | Your own paper trades, logged at live prices |
| Dashboard | `sandbox/server.py`, `frontend/` | Reads the results files and shows them. Local only |

Backtests and live sessions run the **same code**. A backtest feeds the engine stored bars; a live
session feeds it bars as they arrive. That is why a live session can be restarted and reach the same
state: it replays its bars from the start.

## The rules of a simulated trade

1. **Decide at the close.** After a bar closes, each agent sees every bar up to and including it,
   never a later one, and returns orders.
2. **Fill at the next open.** Orders fill at the next bar's opening price. You can't trade at a price
   you have already seen.
3. **Slippage.** A buy fills at `open × (1 + slippage)`, a sell at `open × (1 − slippage)`.
4. **Fees.** `fee = quantity × fill price × fee rate`, taken from cash.
5. **Not enough cash.** A buy that the cash covers at least 90% of is filled for what the cash covers.
   Below that, it is rejected and recorded.
6. **Separate accounts.** Every agent has its own account. One agent crashing or going broke can't
   affect another.

Defaults are 10 bps fees and 5 bps slippage for crypto (1 bps = 0.01%). The stock examples use 1 and 2.

### Leverage and shorting

- **Positions.** A leveraged position puts up `margin` and controls `margin × leverage` of an asset,
  long or short.
- **Liquidation.** An isolated long is closed out when the price falls to
  `entry × (1 + maintenance − 1/leverage)`; a short at `entry × (1 − maintenance + 1/leverage)`.
  The maintenance rate defaults to 0.4%. With cross margin, the whole account is checked instead.
- **Crypto funding.** Perpetual futures pay or charge the real historical funding rate, at the times
  the exchange charged it.
- **Stock margin interest** (backtests, `--margin-rate`). Interest accrues on
  `max(0, long exposure − account equity)`, plus `--borrow-rate` on the value of shorts, over calendar
  time including weekends.

### What is *not* simulated

- **Market impact.** Fills assume your order is too small to move the price.
- **Order book depth, partial fills and queue position.** Every order fills in full at one price.
- **Halts, outages and gaps inside a bar.** Stops only act at bar closes.
- **Taxes, withdrawal limits and broker-specific rules.**
- **Live sessions:** no margin interest or stock borrow fees yet. Leveraged stock agents belong in
  backtests.

## How the results are calculated

Every figure comes from an agent's **equity curve**: the account's value at each bar's close
(cash + holdings at the close + leveraged positions' margin and unrealized profit).

| Figure | Formula |
|---|---|
| Return per bar | `equity[t] / equity[t−1] − 1` |
| Total return | `final equity / starting equity − 1` |
| Yearly growth (CAGR) | `(final / start) ^ (1 / years) − 1`, where `years = bars / bars per year` |
| Volatility | sample standard deviation of per-bar returns × `√(bars per year)` |
| Sharpe ratio | `mean per-bar return / standard deviation × √(bars per year)`. The risk-free rate is taken as 0 |
| Sortino ratio | as Sharpe, but dividing by the root-mean-square of the negative returns only |
| Max drawdown | the largest fall from a running peak: `max(1 − equity / peak so far)` |
| Calmar ratio | `CAGR / max drawdown` |
| Win rate | share of closing trades with a profit after their exit fee and their share of entry fees |
| Exposure | share of bars with any holding or open position |
| Fees | the sum of every fill's fee |

- **Bars per year** is measured from the data's own calendar: 8,760 for hourly crypto, about 252 for
  daily US stocks.
- **The benchmark** buys at the first traded bar's close and holds, with no costs: one symbol
  (`--benchmark SPY`), or every symbol in equal dollar amounts.
- **In-sample and out-of-sample** (`--split`): the same figures computed separately before and from a
  date, so settings tuned on one period can be judged on another.
- **Short runs.** Yearly figures are hidden on the dashboard until a run covers 30 days.

### Reading the figures honestly

- A Sharpe ratio with a risk-free rate of 0 flatters everything when cash pays interest. With cash
  at 4–5%, subtract that from a strategy's yearly growth before being impressed.
- A backtest that beats the benchmark may just have been tuned to. Trust the out-of-sample side.
- A week of live results is noise. The news trader's record means little until it has dozens of
  graded predictions across rising and falling markets.

## Checking the numbers yourself

```bash
.venv/bin/python -m sandbox audit results/etf.json
```

The audit uses none of the engine's accounting or metrics code. From the stored prices and the
results file alone it:

1. **Recomputes the metrics** from the equity curve.
2. **Replays the ledger.** For agents that only buy and sell, it rebuilds cash and holdings from the
   list of fills and values them at each bar's close. That must equal the reported equity at every bar.
3. **Checks every fill:** price = that bar's open moved by the slippage; fee = value × fee rate.
4. **Checks the benchmark** against the raw close-to-close return.

It exits with an error if anything is off by more than rounding. Yearly figures use calendar time in
the audit and bar counts in the engine, so they agree to a fraction of a percent, not exactly.
Leveraged agents get the metric check only; the leverage engine has its own tests against
hand-calculated cases (`tests/test_engine_leverage.py`).

Results audited this way on 16 November 2026 (largest difference found):

| Results | Agents | Equity vs replayed ledger | Fill prices | CAGR |
|---|---|---|---|---|
| SPY and QQQ, 2012–2026, daily | 4 | $0.00 | exact | 0.01 points |
| 8 ETFs, 2007–2026, daily | 6 | $0.00 | exact | 0.01 points |
| Crypto universe, 2018–2026 | all | $0.00 | n/a | 0.07 points |
| Live `main` session, hourly | 7 | $0.00 | exact | n/a (too short) |

## Why a live session can be trusted to match a backtest

- **Same engine,** fed one bar at a time.
- **Closed bars only.** A bar is used 20 seconds after it closes by the local clock, never while forming.
- **Replay.** On restart the session replays every bar since it went live; rule-based agents reach
  the same state, and LLM agents read their earlier answers from a cache, not the API.
- **Append-only records.** The research journal (and the Claude trial's shadow journal), the
  Polymarket bets and your own trades are only ever added to, at the prices of that moment.
  Nothing can be backdated.
- **Analyst calls count from when they were written.** A research run can be written minutes or, if
  the laptop sleeps mid-run, hours after it starts. Each journal entry now records both times, and
  the news trader only acts on a call from the first bar that ends after it was written. Entries
  without a write time fall back to their start time, so replaying them is not exact: a live
  session saw some of those calls later than a replay does, and the NewsTrader agents in the news and
  stocks sessions can trade differently from what they did live. No records were changed: older
  journal entries are read as they are.
