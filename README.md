# Trading Sandbox

A sandbox for building and testing trading agents on real market prices with fake money. Nothing in
it can place a real order.

![The dashboard's overview page](docs/images/overview.jpg)

- **Backtests.** Agents trade through history: crypto from Binance, US stocks and ETFs from Tiingo.
- **Live paper trading.** The same agents trade each new bar as it closes, on real prices with
  simulated fills. Three sessions run in Docker: crypto, a news-driven crypto session, and stocks.
- **Agents.** Rule-based strategies (trend, momentum, mean reversion, risk parity, leverage and
  hedging), swarms that split money between strategies, and LLM agents on free API tiers.
- **Research analyst.** An LLM reads crypto and stock news every 6 hours and writes predictions. A
  news trader acts on them, and a scorekeeper grades every one.
- **A controlled model trial.** Claude Opus 5.5 answers the same briefings as the free model, side
  by side, under a decision rule written down before the trial started. [The write-up](docs/claude-trial.md).
- **Polymarket.** Paper bets on crypto price markets, priced with a volatility model.
- **Your own trades.** Log paper trades at the live price, tracked like the agents'.
- **A dashboard** for all of it, with every trade's reasoning.
- **Hosted 24/7** on an Azure VM, with the dashboard reachable privately over Tailscale.

Every agent gets its own paper account, pays fees and slippage, and is ranked against a
buy-and-hold benchmark. Backtests and live sessions run the same engine.

| | |
|---|---|
| ![Leaderboard and returns](docs/images/leaderboard.jpg) | ![Decision log with each trade's reasoning](docs/images/decision-log.jpg) |

## Documentation

| Read | For |
|---|---|
| [docs/how-it-works.md](docs/how-it-works.md) | The architecture, the exact rules of a simulated trade, and the formula behind every figure |
| [docs/api-keys.md](docs/api-keys.md) | Which keys you need, the free tiers, and how much of each limit this uses |
| [docs/real-trading.md](docs/real-trading.md) | An honest assessment of what is missing before real money, and a staged path |
| [docs/docker.md](docs/docker.md) | Running everything in Docker: keys, where data lives, live sessions |
| [docs/azure-deployment.md](docs/azure-deployment.md) | Hosting it 24/7 on an Azure VM: firewall, SSH tunnel, Tailscale, deploying updates |
| [docs/swarm-design.md](docs/swarm-design.md) | How swarms allocate between strategies |
| [docs/claude-trial.md](docs/claude-trial.md) | The Claude shadow trial: is a paid model a better analyst than a free one? Design, decision rule, results |

**Not financial advice.** This is a research and learning tool. Simulated and paper results do not
predict real ones.

## Can I trust the numbers?

Any results file can be recomputed from raw prices and its own trade ledger, without the engine's
accounting code:

```bash
.venv/bin/python -m sandbox audit results/etf.json
```

It replays every fill to rebuild cash and holdings, checks each fill's price and fee, and recomputes
the metrics. The backtests and the live session audited so far reconcile to the cent.
[How it works](docs/how-it-works.md#checking-the-numbers-yourself) has the details and the formulas.

## Run everything with Docker

```bash
docker compose up -d --build        # dashboard on http://127.0.0.1:8765, plus the live runner
docker compose exec live python -m sandbox live start main --symbols BTCUSDT ETHUSDT SOLUSDT \
    --agents buy_and_hold dual_momentum swarm "swarm:allocator=momentum" \
    --db /app/data/market.db --live-dir /app/data/live --results /app/results
docker compose logs -f live         # watch it trade each hour
docker compose down                 # stop
```

[docs/docker.md](docs/docker.md) has the details: keys, where data lives, and running backtests in Docker.

## Hosting: Azure VM + Tailscale

The live stack (live runner, research analyst, Polymarket bettor and dashboard) runs around the
clock on a small Azure VM instead of a laptop, so hourly bars and the 6-hourly research runs never
stall while the laptop sleeps.

```
 Mac (build machine)                     Azure VM, South Africa North (Ubuntu 24.04)
 ───────────────────                     ───────────────────────────────────────────
 docker buildx --platform linux/amd64    docker compose: live, research, polymarket, dashboard
 docker save | ssh docker load  ───────▶ dashboard bound to 127.0.0.1:8765 only
                                                  │
 phone / laptop on the tailnet  ◀── HTTPS ── tailscale serve (tailnet only)
```

- **Server:** a free-tier `Standard_B2ats_v2` VM (2 vCPU, 1 GB RAM plus 2 GB swap), created with the
  Azure CLI.
- **Deploying:** images are built on the Mac for `linux/amd64` and copied over SSH, because building
  the frontend would run a 1 GB machine out of memory.
  [`deploy/azure/docker-compose.override.yml`](deploy/azure/docker-compose.override.yml) pins the VM
  to those prebuilt images and turns builds off.
- **Network security:** the Azure firewall (NSG) allows only SSH, and only from one home IP. The
  dashboard has no login, so it is never exposed to the internet. Tailscale serves it over HTTPS
  to my own signed-in devices only, with no inbound port opened.
- **Data safety:** the laptop stack is stopped, not deleted, so it can be rolled back. Only one copy
  ever runs at a time, so the trade ledgers can't diverge.

[docs/azure-deployment.md](docs/azure-deployment.md) has every command: creating the VM, the
firewall rule, the SSH tunnel, Tailscale, deploying updates and rolling back.

## Live paper trading

```bash
.venv/bin/python -m sandbox live start main --symbols BTCUSDT ETHUSDT SOLUSDT --agents buy_and_hold dual_momentum
.venv/bin/python -m sandbox live run --all     # keeps running; Ctrl+C to stop
.venv/bin/python -m sandbox live list
```

- **Go-live:** a session starts trading with the hour that is open when it's created. It loads 90 days of
  history first (`--warmup-days`), so strategies have data on day one.
- **Each hour:** when the hour closes, the runner downloads it from Binance, every agent decides, and their orders
  fill at the next hour's open. That's exactly the same code and timing as a backtest.
- **Results:** they go to `results/live-<name>.json` after every hour, so the dashboard shows the session updating
  live.
- **Restarts are free:** a restarted runner rebuilds each session by replaying its own past bars. LLM agents only use
  their cached replies during that replay, so a restart never calls an API or changes past trades.
- **Settings:** every agent, swarm, risk setting and `--llm-*` option from backtests works here too. Keys come
  from `.env`.

## Stocks and ETFs

Daily, dividend- and split-adjusted prices come from Tiingo. That needs a free key, set as `TIINGO_API_KEY` in
`.env`.

```bash
.venv/bin/python -m sandbox download --source tiingo --interval 1d --start 2006-01-01 --end 2026-11-04 \
    --symbols SPY EFA EEM TLT IEF GLD DBC VNQ
.venv/bin/python -m sandbox run --symbols SPY EFA EEM TLT IEF GLD DBC VNQ --interval 1d \
    --start 2007-01-01 --end 2026-11-04 --warmup-days 365 --benchmark SPY --fee-bps 1 --slippage-bps 2 \
    --agents buy_and_hold risk_parity "vol_target_trend:target_vol=0.1" "sma_trend:fast_days=50,slow_days=200" \
    swarm "swarm:allocator=momentum" --out results/etf.json
```

- **Calendar:** it's measured from the data. Weekends and holidays don't distort lookbacks, and yearly figures
  use about 252 trading days, not 365.
- **Days on stock data:** strategy settings in days (lookbacks, `--warmup-days`) count **trading days**. Other
  settings (cooldowns, the swarm's `allocate_every_days`) count calendar days.
- **Decisions:** on daily bars, strategies and the `llm` agent decide once a day unless their spec sets
  `rebalance_every` / `decide_every`.
- **Benchmark:** `--benchmark SPY` compares against holding one symbol. Without it, the benchmark is an
  equal-weight hold of all symbols.
- **`--warmup-days`:** history before `--start` that strategies can see but don't trade. It works for crypto too.
- **Price refreshes:** a Tiingo download refreshes each symbol's whole stored history, because adjusted prices
  change after every dividend.

### Leverage on stocks: margin financing

Crypto leverage pays funding; stock leverage pays **margin interest**. `--margin-rate` (yearly, default 6%) is
charged on long exposure beyond the account's equity, and `--borrow-rate` (default 0.5%) on the value of shorts.
Both accrue over calendar time, weekends included, and each result records `financing_paid`. The
`leveraged_hold` agent holds the first symbol at a constant leverage, the do-it-yourself version of a leveraged ETF.

```bash
.venv/bin/python -m sandbox run --symbols SPY --interval 1d --start 2010-03-01 --end 2026-11-11 --fee-bps 1 \
    --slippage-bps 2 --margin-rate 0.06 --agents buy_and_hold "leveraged_hold:leverage=2" \
    "leveraged_hold:leverage=3" --benchmark SPY --out results/etf-leverage-spy.json
```

$10,000 from March 2010 to November 2026 at a 3% margin rate, against holding each leveraged ETF (ending value,
yearly growth, worst fall):

| | Hold | 2× on margin | 2× ETF | 3× on margin | 3× ETF |
|---|---|---|---|---|---|
| SPY | $90k, 14%/yr, −34% | $320k, 23%, −57% | SSO $309k, 23%, −59% | $703k, 29%, −73% | UPRO $716k, 29%, −77% |
| QQQ | $174k, 19%/yr, −35% | $943k, 31%, −62% | QLD $915k, 31%, −64% | $2.49m, 39%, −81% | TQQQ $2.60m, 40%, −82% |

- **Same thing:** margin and the ETFs end up close. Both lose to daily rebalancing in choppy markets.
- **Falls:** the worst falls were 57–82%, against about 35% for holding.
- **Rate:** at 6% margin the do-it-yourself version falls well behind the ETFs. Leveraged trend strategies
  did worse than holding.
- **Caution:** this is one bull market. The table shows the mechanics; it is not a forecast.

### Live stock sessions

A live session can trade US stocks and ETFs on daily bars from Tiingo with `--source tiingo`:

```bash
docker compose exec live python -m sandbox live start stocks --source tiingo \
    --symbols SPY QQQ NVDA AAPL MSFT TSLA COIN MSTR \
    --agents buy_and_hold "sma_trend:fast_days=50,slow_days=200" "dual_momentum:lookback_days=252,top_k=3" news_trader \
    --warmup-days 400 --db /app/data/market.db --live-dir /app/data/live --results /app/results
```

- **When:** a day's bar counts once that UTC day has ended. Agents decide then, and orders fill at the next
  trading day's open. Weekends are skipped; on a holiday, the session waits.
- **API limits:** one Tiingo request per ticker a day. If a bar isn't out yet, the session waits an hour before
  asking again, so 8 tickers stay far inside the free 50 requests an hour.
- **No leverage live:** live sessions don't charge margin interest, so leveraged agents belong in backtests.

## Wide crypto universe, market research and new strategies

Coins list and delist at different times, so `--universe` runs them on one clock. This example uses 44 coins of
daily data since 2017, including coins that later collapsed or were delisted (LUNA, FTT, XMR, WAVES, MATIC), so
the test isn't only today's survivors:

```bash
COINS="BTCUSDT ETHUSDT BNBUSDT XRPUSDT ADAUSDT SOLUSDT DOGEUSDT TRXUSDT DOTUSDT AVAXUSDT LINKUSDT LTCUSDT BCHUSDT \
  MATICUSDT POLUSDT XLMUSDT ATOMUSDT ETCUSDT XMRUSDT EOSUSDT LUNAUSDT FTTUSDT UNIUSDT FILUSDT NEARUSDT ALGOUSDT \
  VETUSDT ICPUSDT TONUSDT SHIBUSDT APTUSDT SUIUSDT XTZUSDT NEOUSDT IOTAUSDT DASHUSDT ZECUSDT WAVESUSDT THETAUSDT \
  AAVEUSDT HBARUSDT ARBUSDT OPUSDT PEPEUSDT"
.venv/bin/python -m sandbox download --symbols $COINS --interval 1d --start 2017-08-01 --end 2026-11-05
.venv/bin/python -m sandbox run --universe --symbols $COINS --interval 1d --start 2018-07-01 --end 2026-11-05 \
    --warmup-days 300 --split 2023-01-01 \
    --agents buy_and_hold btc_regime alt_season xs_momentum breakout "breakout:regime_days=200" \
    swarm "swarm:allocator=momentum" --swarm-specialists btc_regime alt_season xs_momentum breakout dual_momentum \
    --out results/crypto-universe-2018-2026.json
```

**How the universe works:**
- **The first symbol** (BTCUSDT, or SPY for stocks) sets the clock. It is the *anchor* for the market-wide
  strategies, and it is the default benchmark.
- **Joining:** a coin appears to agents `--min-history-days` (default 30) after its first bar. Its history starts at
  its listing.
- **Leaving:** after a coin's last bar, anything still held in it is sold at its last close. A gap of more than 7
  days ends a coin's life, since what follows is usually a different token re-using the ticker (`LUNAUSDT` after
  2022).
- **Orders:** an order for a coin that isn't trading is rejected.
- **Liquidity:** the new strategies only pick from the `universe_size` (default 20) most traded coins at each point
  in time, judged from past dollar volume, so the universe isn't chosen with hindsight.

**The researcher (`sandbox/research`):** a shared market briefing computed from closed bars with plain math. It's
free, instant and repeatable, and covers:
- the anchor's trend against its 200-day average, plus its 30-day return and volatility
- breadth: the share of assets above their 50- and 200-day averages
- rotation: the share of the other assets beating the anchor over 90 days, crypto's "altcoin season" measure
- a regime label: `risk_off`, `anchor_led` or `broad`

**Strategies that use it:**

| Agent | Rule |
|---|---|
| `btc_regime` | While Bitcoin is above its 200-day average: half in Bitcoin, the rest in up to 3 altcoins in an uptrend. Otherwise cash. |
| `alt_season` | When at least half the altcoins beat Bitcoin over 90 days, hold the 5 strongest. Otherwise hold Bitcoin. Cash while Bitcoin is below its 200-day average. |
| `xs_momentum` | Every 7 days, hold the 5 best 28-day performers, weighted by 1 / volatility. Positive returns only. |
| `breakout` | Buy a new 20-day high, sell a new 10-day low, up to 5 positions. |

**Using it elsewhere:**
- **Regime filter:** `regime_days=200` adds a cash switch to any weight strategy or swarm, e.g.
  `"xs_momentum:regime_days=200"`.
- **AI agents:** `brief=1` adds the briefing to the AI agent's prompt (`"llm:brief=1"`) or the swarm's AI picker's
  (`"swarm:allocator=llm,brief=1"`). It's off by default, so earlier prompts and cached replies are unchanged.

**Out-of-sample testing:** `--split DATE` also scores the periods before and after that date separately. It prints
an extra table, and the dashboard shows it as "In-sample vs out-of-sample". Choose settings by looking only at the
first period, then judge them on the second.

## Leverage, shorting and hedging

Three strategies trade long and short with leverage, as perpetual futures:

| Agent | Rule |
|---|---|
| `levered_trend` | Long Bitcoin above its 200-day average, short below (`allow_short=0` for flat instead), sized to a 50% yearly volatility target, at most `max_leverage` (2x). |
| `pairs` | Pairs trading: for the 5 most traded coins, shorts the rich side and buys the cheap side of the coin/Bitcoin pair when their gap is over 2 standard deviations; exits under 0.5, stops out over 4. Market-neutral. |
| `hedged_momentum` | Long the 5 strongest coins of the last 4 weeks, short Bitcoin by their combined beta, so it bets on the leaders beating Bitcoin rather than on the market. `short_losers=1` also shorts the weakest coins. |

```bash
.venv/bin/python -m sandbox download --funding --symbols $COINS --interval 1d --start 2017-08-01 --end 2026-11-07
.venv/bin/python -m sandbox run --universe --funding --symbols $COINS --interval 1d --start 2018-07-01 \
    --end 2026-11-07 --warmup-days 300 --split 2023-01-01 \
    --agents levered_trend "levered_trend:allow_short=0" pairs hedged_momentum "hedged_momentum:short_losers=1"
```

**Basis trade (`basis_trade`).** Cash and carry: it buys a coin on spot and shorts the same quantity of its
perpetual future.
- **How it earns:** the two legs cancel out price moves, and the short collects funding.
- **Which coins:** it holds the `n_assets` coins with the best funding over the last 7 days, among the
  `universe_size` most traded. With the defaults (1 and 1), that's Bitcoin only.
- **When it's in:** it enters at `min_apr` (5% a year) and leaves below `exit_apr` (0%). Otherwise it waits in cash.
- **Sizing:** about 81% of the portfolio goes in each leg. Spot pays for itself, and the rest backs the short's
  margin and fees. Spot counts as collateral at 90%, as on exchanges with portfolio margin.
- **Caveat:** perpetual prices are taken to equal spot, so the real trade's day-to-day basis wobble isn't
  modelled. That makes its volatility look smaller and its Sharpe look much higher than they would be.

```bash
.venv/bin/python -m sandbox run --universe --funding --symbols $COINS --interval 1d --start 2018-07-01 \
    --end 2026-11-07 --warmup-days 300 --split 2023-01-01 \
    --agents basis_trade "basis_trade:min_apr=-10,exit_apr=-10" "basis_trade:n_assets=3,universe_size=10"
```

**Funding.** `download --funding` stores each coin's Binance perpetual-futures funding history, and
`run --funding` charges it:
- **Payments:** every 8 hours, longs pay shorts the funding rate times the position's value (the reverse when the
  rate is negative). In bull markets this can cost leveraged longs tens of percent a year.
- **Availability:** a coin can only be levered or shorted once its perpetual market existed (Bitcoin's opened in
  September 2019). Strategies see which coins are available in `market.perps`.
- **Without `--funding`:** positions pay no funding and there's no availability limit, which flatters leverage.

**Margin.**
- **Cross margin:** these strategies use it, so the legs of a hedge back each other, and only the whole account
  can be liquidated. That happens when its equity, with every position at its bar's worst price, no longer
  covers the maintenance margin, and it wipes out the account.
- **Exposure cap:** `max_leverage` caps longs plus shorts as a multiple of the portfolio.
- **Rebalancing:** shrinking a position closes part of it; growing it opens another for the difference.
- **Prices:** perpetual prices are taken to equal spot prices.
- **Not modelled:** SHIB and PEPE, which trade as `1000SHIB`/`1000PEPE` futures, can't be levered or shorted here.
- **Other agents:** the other agents still trade spot only. Isolated-margin positions are still available to agents
  that open them directly.

## News research agent

Three agents work together, live and forward-only:

1. **Researcher** (`python -m sandbox research`). Every 6 hours it reads free sources:
   - news RSS feeds (CoinDesk, Cointelegraph, The Block, Decrypt, Bitcoin Magazine)
   - Google News searches
   - Binance listing and delisting announcements
   - the Fear & Greed index, CoinGecko trending coins and stablecoin supply
   - Binance prices, funding and open interest, and Hyperliquid's markets (HYPE and pre-launch perpetuals)
   - stock-market news from Google News: two market searches and one per company (`--stocks`), with a third of
     the briefing's headline room kept for them
   - daily prices of US stocks and ETFs from Tiingo (`--stocks`, default SPY QQQ NVDA AAPL MSFT TSLA COIN MSTR):
     8 requests a run, 32 a day

   An LLM (Groq, then Mistral if it fails) turns that into a market view and up to 5 predictions:
   coin or stock, long or short, conviction 1–10, horizon 1–30 days, the catalyst, and what would prove it wrong. Every run
   is appended to `data/research/journal.jsonl` with the prices at that moment, and nothing is ever edited.
2. **Trader** (`news_trader` agent, in a live session). It trades the open predictions:
   - **Sizing:** `max_per_idea` × conviction/10 per idea (30% at 10/10), capped at `max_leverage` gross (1×).
   - **When:** each idea is used only from the bar after it was written, so restarts replay exactly.
   - **Exit:** it holds until the horizon ends, and drops the idea if the price moves `stop_loss` (8%) against it.
3. **Scorekeeper.** It grades each prediction when its horizon ends: the move from the price it was made at,
   signed by its direction, counting as a hit when it beats a 0.3% round trip. Results are grouped by conviction to
   show whether high-conviction calls really win more often. It writes `results/research-scorecard.json`.

```bash
.venv/bin/python -m sandbox research once                 # one run now
.venv/bin/python -m sandbox research score                # the scorecard so far
docker compose up -d                                      # includes the `research` service (every 6 hours)
docker compose exec live python -m sandbox live start news --symbols BTCUSDT ETHUSDT SOLUSDT XRPUSDT BNBUSDT \
    DOGEUSDT HYPEUSDT ADAUSDT LINKUSDT SUIUSDT --agents news_trader "news_trader:allow_short=0" buy_and_hold \
    --db /app/data/market.db --live-dir /app/data/live --results /app/results
```

**Why it can't be backtested:** an LLM reading old news already knows what happened next, and free news archives
aren't point-in-time. Its record only means something going forward. The dashboard's **Research** page shows the
latest view, the briefing it read, every prediction and the calibration table, with a switch between the free
model and Claude (see below).

**Cost:** about 4 LLM calls a day of roughly 4,000 tokens each, well inside Groq's free tier.

### The Claude shadow trial

Would a paid model be a better analyst? After every baseline run, Claude Opus 5.5 reads the
identical briefing and writes its own predictions to `data/research/shadow-journal.jsonl`. Two paper
accounts of its own (the `live-claude` service) trade them; the free model's accounts never see them. The same scorekeeper grades both, and `python -m sandbox research compare` pairs
them run by run. The verdict waits for 120 finished paired runs, and Claude only "wins" if the
95% confidence interval of the paired difference is above zero. Both rules were fixed before the
trial began. It costs about $8–10 a month and is skipped, at no cost, until `ANTHROPIC_API_KEY` is
set. [docs/claude-trial.md](docs/claude-trial.md) has the design, its limits and the results.

**Safety:** headlines are untrusted text from the internet. The model is told to treat them as reported claims and
never follow instructions inside them, and its answers must fit a strict JSON schema of tradable coins.

## Polymarket (paper betting)

Polymarket lists Bitcoin and Ethereum price markets that resolve on Binance prices, the data this sandbox
already uses:
- **"Above":** the 12:00 ET one-minute close must be above a strike.
- **"Hit":** any one-minute high or low that day must touch a strike.

A volatility model, the options-pricing maths, gives each one a probability: finishing above for "above", touching
the strike (reflection principle) for "hit". `sandbox/polymarket` reads Polymarket's public APIs (no account) and:

- **Backtests** the model against the market on every resolved daily market, using only data available at the
  decision time: 24 hours before an "above" market resolves, 2 hours into a "hit" market's day. It compares Brier
  scores and paper bets placed when the edge beats Polymarket's taker fee (`0.07 × price × (1 − price)` per share)
  plus a 1¢ spread.
- **Paper-bets live** (Docker `polymarket` service, hourly) at the real best ask, with the fee. By default it bets
  only on daily "hit" markets, the kind the backtest favoured. Bets go to `data/polymarket/bets.jsonl` and are
  settled on Polymarket's outcome.
- **Feeds the crowd's odds** on crypto and macro markets into the research analyst's briefing.

```bash
.venv/bin/python -m sandbox polymarket scan                 # open markets: model vs market
.venv/bin/python -m sandbox polymarket paper                # one round of paper bets and settlements
.venv/bin/python -m sandbox polymarket backtest --days 180  # needs hourly BTCUSDT/ETHUSDT in data/market.db
```

**Backtest results (May–November 2026, 9,242 resolved markets):**
- **"Hit" markets:** the model was better calibrated than the market (Brier 0.144 vs 0.158 on 1,866 contested
  markets), and its paper bets made about +12% after fees.
- **"Above" markets:** the market was better calibrated, and the model's bets lost 12–18%.

**Caveats:**
- The "hit" edge is only borderline significant (t ≈ 1.9 on 308 coin-days) and swings month to month.
- Four volatility settings were tried, which makes a lucky winner more likely.
- The backtest prices are past traded prices, which may not have been available to buy in thin markets.
- The live paper bets, at real asks, are the real test. Fake money only.

## Ethan's trades (your own paper trades)

Log your own paper trades, on stocks and ETFs (e.g. NVDA) or crypto pairs (e.g. BTCUSDT), from the dashboard's
**Ethan's trades** page or the CLI.
- **Live prices only:** each trade is recorded at the live price the moment you log it (Tiingo for stocks,
  Binance for crypto), so nothing can be backdated.
- **Costs:** 0.02% a side for stocks, 0.15% for crypto.
- **Tracking:** open positions are marked to live prices. An optional stop and target are flagged when hit
  (closing is up to you).
- **Record:** trades go to an append-only ledger, `data/manual/trades.jsonl`, with your note on why.

```bash
.venv/bin/python -m sandbox mytrades open NVDA short 1000 --note "Huang stepped down" --stop 180
.venv/bin/python -m sandbox mytrades list
.venv/bin/python -m sandbox mytrades close <id>
```

**Notes:**
- Stock prices need `TIINGO_API_KEY`. They come from IEX: live during US market hours, last trade otherwise.
- **API limits:** the page fetches every open stock in one request and reuses quotes for 5 minutes (crypto for
  30 seconds), at most 12 Tiingo requests an hour.
- Short borrow fees aren't charged.
- The dashboard's only write is this ledger, through `POST /api/mytrades`, which accepts same-origin JSON only.

## Quick start (backtests, without Docker)

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"

# Offline smoke test on made-up prices (no network; mainly used by the automated tests)
.venv/bin/python -m sandbox demo

# Real data: download hourly candles from Binance's public market-data API, then backtest
.venv/bin/python -m sandbox download --symbols BTCUSDT ETHUSDT SOLUSDT --interval 1h --start 2025-01-01 --end 2025-07-01
.venv/bin/python -m sandbox run --symbols BTCUSDT ETHUSDT SOLUSDT --interval 1h --start 2025-01-01 --end 2025-07-01 \
    --agents buy_and_hold random sma_crossover:fast=10,slow=30 mean_reversion --out results/h1-2025.json

.venv/bin/python -m pytest -q
```

## Dashboard

Every `--out results/<name>.json` file shows up in a local dashboard. It includes:

- an overview that leads with the live sessions: each one's status (sessions with an error, or that have stopped
  updating, are listed first and called out), its leading agent and how far that agent is ahead of the benchmark.
  Backtests sit in a folded section below
- for each run, a one-line verdict ("DualMomentum leads at −4.3%, 28.1 pts ahead of the benchmark") and a
  leaderboard with the main columns (more on request). Agents that haven't traded yet are greyed out, listed last,
  and never counted as the leader: holding the starting cash isn't a result
- equity and drawdown curves against the benchmark
- risk vs return
- fees vs return
- for each agent: its trades, swarm allocations over time, and Claude decisions with their rationale

```bash
cd frontend && npm install && npm run build && cd ..   # once, and after frontend changes
.venv/bin/python -m sandbox serve                      # then open http://127.0.0.1:8765
```

It only listens on your own machine. For frontend development, see [frontend/README.md](frontend/README.md).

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
| `sandbox/data/` | Binance and Tiingo downloaders, SQLite candle store, synthetic prices, calendars |
| `sandbox/engine/` | `Account` ledger and `Broker` (fills, fees, slippage, leverage, liquidation) |
| `sandbox/replay.py` | The engine loop: steps every agent through bars, funding and financing |
| `sandbox/metrics.py` | Return, CAGR, Sharpe, Sortino, max drawdown, win rate, exposure |
| `sandbox/audit.py` | Independent recomputation of a results file (`python -m sandbox audit`) |
| `sandbox/agents/` | Strategies, the LLM agent, the news trader, and the catalog behind the dashboard's descriptions |
| `sandbox/portfolio/` | Weight-strategy pipeline, risk overlays, leverage, weights → orders |
| `sandbox/swarm/` | Swarms: specialists, allocators, shadow accounts |
| `sandbox/llm/` | LLM providers, fallback chain, response cache |
| `sandbox/live/` | Live paper-trading sessions and the runner |
| `sandbox/news/`, `sandbox/research/` | News sources, the research analyst, its journal and scorekeeper |
| `sandbox/polymarket/` | Polymarket markets, pricing model, backtest and paper book |
| `sandbox/manual/` | Your own paper trades |
| `sandbox/server.py`, `frontend/` | The dashboard's API and its React app |
| `sandbox/names.py` | Plain-English names for runs and agents on the dashboard; the recorded names never change |
| `sandbox/cli.py` | `python -m sandbox {download,run,demo,agents,live,research,polymarket,mytrades,audit,serve}` |
| `Dockerfile`, `docker-compose.yml` | Dashboard, live runner, research and Polymarket services |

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

## Weight-based strategies and risk settings

Most strategies only decide **what to hold**: `target_weights(ctx)` returns a share of portfolio value per
asset, and the rest is cash. A shared pipeline (`sandbox/portfolio/`) then applies risk overlays, decides
whether a trade is due, and turns the weights into orders. These strategies work on daily closes sampled
from the hourly data and re-decide once a day. Window settings are in days.

| Key | Holds |
|---|---|
| `dual_momentum` | The `top_k` (2) best performers over `lookback_days` (30), only if their return is positive |
| `inverse_vol` | Everything, weighted by 1 / daily volatility |
| `sma_trend` | Each asset (1/N) while its 20-day average is above its 50-day average |
| `vol_target_trend` | `sma_trend`, with exposure scaled toward 50% yearly volatility |
| `macd_trend` | Each asset (1/N) while MACD(12, 26) is above its 9-day signal line |
| `rsi_reversion` | An asset (1/N) from RSI < 35 until RSI > 60 |
| `bollinger_reversion` | An asset (1/N) from a close below the lower band until it is back above the middle |
| `risk_parity` | Everything, sized so each asset contributes equal risk |

Every weight-based strategy (and the `llm` agent) also takes these settings, all off by default:

| Setting | Effect |
|---|---|
| `max_weight=0.4` | No asset above 40%; the excess stays in cash |
| `target_vol=0.5` | Scale total exposure toward 50% yearly volatility (never above 100% invested) |
| `risk_parity=1` | Reshape weights so each held asset contributes equal risk |
| `max_drawdown=0.2`, `cooldown_days=7` | Sell everything after a 20% fall from the peak, wait 7 days, then re-engage with a fresh peak |
| `max_turnover=6` | Buy at most 6× the portfolio's value per rolling year; sells are never blocked |
| `rebalance_every=24`, `min_trade=0.02` | Re-decide every 24 bars; skip per-asset changes under 2% of value |

Example: `--agents dual_momentum "dual_momentum:target_vol=0.5,max_drawdown=0.2" "llm:max_weight=0.4"`.

Note that `max_drawdown` limits each fall from a peak, not the total drawdown, because the peak resets each time the
breaker re-engages. Also, `rsi_reversion` and `bollinger_reversion` only update their state on decision bars, so a
signal that comes and goes during a breaker cooldown is missed.

## Swarm

A swarm runs several weight strategies ("specialists") and an allocator that decides how much capital each one
gets. The details are in [docs/swarm-design.md](docs/swarm-design.md).

```bash
.venv/bin/python -m sandbox run ... --agents swarm "swarm:allocator=momentum" "swarm:allocator=claude,max_drawdown=0.2" \
    --swarm-specialists dual_momentum vol_target_trend macd_trend sma_trend rsi_reversion bollinger_reversion risk_parity inverse_vol
```

- **Specialists** say what they'd hold, once a day by default. They don't trade.
- **Shadow records.** Each specialist gets a simulated equity curve, after costs, that uses only past prices. The
  swarm's own circuit breaker never changes these records.
- **Allocators:**
  - `equal`: the same share each.
  - `momentum`: the top 3 by 30-day shadow Sharpe, in proportion to it, after 30 days of equal shares.
  - `claude`: Claude reads every specialist's rule, current picks and record, plus the anonymized market summary,
    and chooses the shares. It allocates weekly by default (`allocate_every_days`). If a call fails, it keeps its
    previous shares.
- **One combined book.** The holdings are the share-weighted mix of what the specialists want, run through the
  usual risk settings in one account, so opposing trades net out.
- **Spec options:** `allocator` (`equal`, `momentum`, or `llm`, also accepted as `claude`), `allocate_every_days`,
  `max_specialist`, `top_k` (momentum), `max_calls` (llm), plus every risk setting above. The LLM allocator uses the
  same `--llm-*` flags as the `llm` agent (see below).

## LLM providers

The `llm` agent and the swarm's `llm` allocator use Claude by default. They can also use free OpenAI-compatible
APIs, with the same prompts, schema, cache, call budget and error handling:

| `--llm-provider` | Key (environment variable) | Default `--llm-model` | Notes |
|---|---|---|---|
| `anthropic` (default) | `ANTHROPIC_API_KEY` | `claude-opus-5-5` | Needs `pip install -e ".[llm]"` |
| `gemini` | `GEMINI_API_KEY` | `gemini-3.8-flash` | Free tier on Flash models; limits are shown in Google AI Studio |
| `mistral` | `MISTRAL_API_KEY` | `mistral-medium-latest` | Free tier; check model names in the Mistral console |
| `groq` | `GROQ_API_KEY` | `openai/gpt-oss-120b` | About 200k tokens a day free: fine for a weekly allocator, too tight for the daily agent |
| `openrouter` | `OPENROUTER_API_KEY` | (none, so pass `--llm-model`) | Pick a model that supports structured outputs |
| `ollama` | (none, runs locally) | `gpt-oss:20b` | Install Ollama, then `ollama pull gpt-oss:20b` (needs ~16 GB of memory) |

```bash
export GEMINI_API_KEY=...
.venv/bin/python -m sandbox run --symbols BTCUSDT ETHUSDT SOLUSDT --start 2026-07-01 --end 2026-10-31 \
    --agents dual_momentum "swarm:allocator=momentum" "swarm:allocator=llm" llm \
    --llm-provider gemini --out results/gemini-jul-oct.json
```

### Fallback providers

Free tiers run out. `--llm-fallback` lists providers to use, in order, when the main one stops:

```bash
.venv/bin/python -m sandbox run --symbols BTCUSDT ETHUSDT SOLUSDT --start 2026-07-01 --end 2026-10-31 \
    --agents "swarm:allocator=llm" llm --llm-provider groq --llm-fallback mistral gemini
```

- **When it switches:** for each decision, the next provider is asked if the current one:
  - has stopped (quota used up, no key, a persistent error), and is skipped from then on
  - fails this once (it is tried again at the next decision)
  - gives no usable reply
- **Missing keys:** a provider without a key is skipped, so you can list providers before you have their keys.
- **Repeatable:** before calling anyone, every provider's cache is checked. A re-run repeats exactly the decisions it
  made before, whichever provider made them.
- **Models:** `PROVIDER=MODEL` picks a model, e.g. `--llm-fallback openrouter=vendor/model:free`. `--llm-effort` and
  `--llm-json` apply to all of them, and `--llm-base-url` to the main one only.
- **Names and dashboard:** agents show the chain, e.g. `Groq(openai/gpt-oss-120b,every=24,fallback=mistral+gemini)` or
  `Swarm(groq+mistral+gemini)`. The dashboard's LLM usage card lists each provider's calls and whether it stopped.
- **Live sessions:** `live start ... --llm-provider groq --llm-fallback mistral gemini` saves the chain, with models,
  in the session.

- **Keys:** read from the environment only, and never written to the cache, results or logs.
- **Names:** agents are named after the provider, e.g. `Gemini(gemini-3.8-flash,every=24)` or `Swarm(groq)`.
- **JSON output:** if a model rejects strict JSON schemas, add `--llm-json object`. That asks for plain JSON and puts
  the schema in the instructions.
- **Endpoints:** `--llm-base-url` points a provider at a different endpoint, e.g. Ollama on another machine.
- **Retries:** rate limits (429) and server errors are retried twice, honouring a `Retry-After` of up to a
  minute. After that, the agent keeps its positions until the next decision.
- **Stopping:** LLM calls stop for the rest of the run, and the agent or allocator keeps its last positions, after
  any of these:
  - a longer `Retry-After`, which usually means a daily free quota is used up
  - 3 failed calls in a row
  - a missing or malformed key
  - any other 4xx error (bad request, auth, out of credits, request too large)
- **Groq:** the free tier counts requested output tokens against its per-minute limit, so Groq requests are capped
  at 4,500 output tokens.
- **Effort:** `--llm-effort` is sent to Claude, Gemini, and gpt-oss models on Groq and Ollama. Other models
  ignore it.
- **Cost:** the estimate is only tracked for Claude. Other providers show "unknown", and Ollama shows $0.
- **Comparisons:** results from different models aren't directly comparable. Each model has its own training
  cutoff, so keep anonymization on.

## Claude agent

`llm` is an agent that asks Claude (default `claude-opus-5-5`) for target portfolio weights, once a day by default:

```bash
.venv/bin/pip install -e ".[llm]"
export ANTHROPIC_API_KEY=...   # or `ant auth login`
.venv/bin/python -m sandbox run --symbols BTCUSDT ETHUSDT SOLUSDT --interval 1h --start 2026-07-01 --end 2026-10-31 \
    --agents buy_and_hold sma_crossover llm --out results/claude-jul-oct-2026.json
```

- **How it works.** Every `decide_every` bars Claude gets each asset's recent returns, volatility, trend and the
  last 14 daily closes, plus the portfolio and its own last three decisions. It replies with a JSON-schema answer:
  a weight per asset and a one-or-two-sentence rationale. Code turns the weights into spot orders, skipping changes
  under 2% of portfolio value and keeping 1% in cash.
- **No memorized history.** By default assets are renamed ASSET_A/B/C…, prices are indexed to 100 and dates are
  hidden. Also test on data after the model's training cutoff (Claude Opus 5.5: June 2026), as in the example above.
- **Cost.** One call per decision. The example above makes 115 calls. `max_calls` (default 200) caps the decisions per
  run, whether they come from the API or the cache. After the cap, the agent holds its positions. Every reply is cached
  in `data/llm_cache/` by a hash of the exact request, so re-running the same backtest is free and gives identical
  results (unless a call failed the first time, in which case that decision is retried). Token usage and estimated
  cost are printed after the run and saved under `extra` in the results file. The estimate uses the requested model's
  prices, even when a fallback model answered.
- **Sizing.** Orders are sized from the decision bar's close and fill at the next open. Crypto trades 24/7, so the two
  are almost identical. On data with overnight gaps, a jump of more than about 1% can get the last buy rejected.
- **Failures.** A refusal or an unusable reply means "hold" for that decision. A missing key, auth error or bad
  request stops the agent for the rest of the run (it holds its positions). Transient errors are retried at the next
  decision. Server-side fallbacks (`fallbacks: "default"`) are on, so a declined request is retried on another model.

Options: `llm:decide_every=24,max_calls=200,warmup_days=7,rebalance_threshold=0.02,anonymize=1`, plus
`--llm-model`, `--llm-effort` (default `medium`) and `--llm-cache` (`none` disables the cache).

## Caveats

- **LLM agents and history:** language models already know roughly how BTC and ETH moved during their
  training period. Backtest LLM agents on data from after the model's training cutoff, or on
  synthetic or anonymized prices.
- **Overfitting:** tune parameters on one date range and judge them on a different one.
- Fills assume your order is too small to move the price; very large orders on thin markets would fill worse in reality.
- **Short live records:** a few weeks of paper results, in one kind of market, is not evidence of an edge.
- **Not ready for real money:** there is no broker connection, kill switch or alerting.
  [docs/real-trading.md](docs/real-trading.md) lists what is missing.
