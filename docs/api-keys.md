# API keys and free tiers

Everything here runs on free tiers. Keys go in `.env` in the project root (copy
[`.env.example`](../.env.example)); the file is never committed. Limits change, so treat the figures
below as "checked on 16 November 2026" and confirm on each provider's own limits page.

## What needs a key

| Key | Used for | Needed? |
|---|---|---|
| none | Crypto prices, funding, announcements (Binance public data), Hyperliquid, Polymarket, CoinGecko, Fear & Greed, news feeds, Google News | Works out of the box |
| `TIINGO_API_KEY` | US stock and ETF prices: backtests, live stock sessions, the analyst's stock prices, your own stock trades | Only for stocks |
| `GROQ_API_KEY` | The LLM behind the research analyst and LLM agents | Only for LLM features |
| `MISTRAL_API_KEY` | Backup LLM when Groq is rate-limited or down | Recommended |
| `OPENROUTER_API_KEY` | A second backup LLM | Optional |
| `ANTHROPIC_API_KEY` | The [Claude shadow trial](claude-trial.md) (about $8–10 a month); also a provider you can pick with `--llm-provider` | Optional, paid. Without it the trial is skipped at no cost |
| `GEMINI_API_KEY` | Another LLM provider you can pick with `--llm-provider` | Optional |

Rule-based strategies, backtests on crypto, the dashboard and Polymarket paper betting need no key at all.

## Free tiers and how much of them this uses

### Tiingo (stock prices): [tiingo.com](https://www.tiingo.com)

Free plan: 50 requests an hour, 1,000 a day, 500 different symbols a month.

| What | Requests |
|---|---|
| Live stock session (8 tickers) | 8 a day, plus 8 an hour only while a bar is late |
| Research analyst (8 tickers, every 6 hours) | 9 a run (8 daily prices, 1 live quote), plus 1 per open stock prediction for the scorekeeper: at most 17 a run, 68 a day |
| Your trades page | At most 12 an hour while it is open (all stocks in one request, cached 5 minutes) |
| A backtest download | 1 per symbol |

Worst hour: about 37 of the 50 allowed. A day: under 200 of 1,000.

### Groq (main LLM): [console.groq.com](https://console.groq.com)

Free plan for `openai/gpt-oss-120b`, as the API reports it: 1,000 requests a day and 8,000 tokens a
minute. One research run is a single request of about 4,000 tokens in, and the analyst runs 4 times
a day. A swarm's LLM allocator asks once a week. That is under 1% of the daily requests. The
per-minute token limit is the tight one: it is why prompts are capped at about 13,000 characters.

### Mistral (backup LLM): [console.mistral.ai](https://console.mistral.ai)

The free "Experiment" plan has to be **activated** in the console (it asks for a phone number, and
it allows your requests to be used for training). A key from an account without an active plan is
refused with `429 Rate limit exceeded` and a limit of 0 requests a minute: if you see that, pick the
plan under Workspace → Billing/Plans, then check Limits.

On the free plan, the limits page lists more models than the API will serve. Checked on 23 November
2026: `ministral-14b-2512` works (2 requests a minute, 40,000 tokens a minute), while
`mistral-medium-latest` and `mistral-small-latest` return a limit of 0. The research service uses
`ministral-14b-2512` as its backup.

### OpenRouter (optional second backup): [openrouter.ai](https://openrouter.ai)

Models whose names end in `:free` allow about 50 requests a day (20 a minute), which covers this
project's handful of calls. Add it with `--llm-fallback mistral openrouter=<model>:free`, choosing a
model that supports structured (JSON schema) output.

### Not worth it here

- **Gemini's free tier** worked but took 2–4 minutes a reply, so it was dropped from the default chain.
- **Cerebras** offers trial credits after adding a payment method, not a standing free tier.
- **Ollama** (local models) needs more memory than an 8 GB laptop has to run a capable model quickly.

## Worth setting up later

| Service | Free tier | What it would add |
|---|---|---|
| [Alpaca](https://alpaca.markets) | Paper-trading account with an API; live US stock quotes | A real broker's paper account: the first step toward real trading (see [real-trading.md](real-trading.md)), and live stock prices without Tiingo's hourly limit |
| [Finnhub](https://finnhub.io) | 60 requests a minute | Company news and earnings dates per ticker, better than Google News searches |
| [FRED](https://fred.stlouisfed.org/docs/api/api_key.html) | Free key | Interest rates and economic data for the analyst's briefing |

None of these is wired in yet.

## Checking your keys

Never paste a key into a chat, an issue or a commit. To check they work:

```bash
.venv/bin/python -m sandbox research once      # uses Groq (then Mistral), Tiingo and every news source
docker compose logs --tail 20 research         # shows which sources or providers failed, by name
```

The dashboard's Research page lists any source that failed in the latest run and warns when no run
has succeeded for 13 hours. Each agent's page shows its LLM calls per provider and whether one stopped.
