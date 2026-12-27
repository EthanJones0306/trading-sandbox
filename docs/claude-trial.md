# The Claude shadow trial: does a paid model make better market calls?

**Status: deployed; first paired run due on 22 December 2026 at about 10:01 UTC.** This page records the question, the design and the rule for deciding
the result, all written down *before* any results exist. Results go in the
[Results](#results) section as they arrive.

## The question

Every 6 hours, this project's research analyst reads a briefing of market data and news and makes
up to 5 predictions ("BTC down over 7 days, conviction 7/10"). Today a free model does that work:
`openai/gpt-oss-120b` on Groq's free tier, with Mistral as a backup.

A paid frontier model, Claude Opus 5.5, would cost about $8–10 a month for the same job. It will
almost certainly *write* better analysis. The real question is narrower and harder:

> On the same briefings, at the same moments, do Claude's predictions make more money than the
> free model's after costs? And are its confident calls actually more reliable?

Better writing doesn't answer that. Short-term price moves are mostly noise, and the news in the
briefing is public: the market may already have priced it in. A smarter reader of the same
headlines may have no edge at all. Running both side by side is the only way to find out.

## Hypothesis

Written on 22 December 2026, before the first paired run:

> **Claude will do better.** Over the same runs, Claude Opus 5.5's predictions will have a higher
> average result than the free model's.

The free model sets a high bar. On the same day its record stood at 242 graded predictions, a 63%
hit rate and an average result of +4.27%. Many of those predictions overlap in time, so part of that
may be one favourable stretch of market. They were all made before the trial and don't count in it.

The hypothesis is supported only if the verdict below is "Claude ahead". "No clear difference" or
"baseline ahead" means it was not, and this page will say so.

## Design

```
                       ┌──► baseline analyst (Groq, free) ──► journal.jsonl ──► news traders (live)
 every 6 hours:        │                                         │
 one briefing ─────────┤                                         ▼
 (same prices, news)   │                                    scorekeeper ──► trial report
                       └──► shadow analyst (Claude) ─────► shadow-journal.jsonl ──▲
                                                                 │
                                                                 └──► Claude's own paper accounts
                                                                      (since 26 December 2026)
```

1. **Same briefing.** Each run collects the market data and news once. The baseline analyst
   answers first, and its entry is written immediately, so the live news traders never wait for
   Claude. Then Claude gets the identical briefing and system prompt.
2. **Own history.** Each analyst is reminded of *its own* open predictions, just as the baseline
   always has been. That section of the briefing is the only part that can differ.
3. **Separate, append-only journal.** Claude's answers go to `data/research/shadow-journal.jsonl`,
   written once at the prices of that moment and never edited, like the main journal.
4. **Separate accounts.** The free model's news traders only read the main journal. The trial cannot
   change any of their results, and it isn't affected by replays (live sessions never call the analyst).
5. **Same grading.** Both journals are graded by the same scorekeeper: the move from the price at
   prediction time to the price when the horizon ends, signed by direction. A call counts as a hit
   when it beats a 0.3% round trip in fees and slippage.
6. **Pairing.** Claude runs only after a successful baseline run, so every Claude run has a
   baseline twin with the same timestamp. A failed baseline run (provider outage) costs nothing:
   Claude is skipped because there would be nothing to compare against.

The code is in [`sandbox/research/trial.py`](../sandbox/research/trial.py), with tests in
[`tests/test_research_trial.py`](../tests/test_research_trial.py). The tests use fake models and
hand-checked numbers and never touch the network.

### What each analyst runs on

| | Baseline | Challenger |
|---|---|---|
| Model | `openai/gpt-oss-120b` (Groq free tier); `ministral-14b-2512` if Groq fails | `claude-opus-5-5` |
| Reasoning effort | low | medium |
| Reply limit | 4,000 tokens | 16,000 tokens (its thinking counts against the limit) |
| Cost | free | about $0.05–0.10 a run, tracked from real token counts |
| If it declines | – | Anthropic's server-side fallback re-asks another Claude model; the report counts which model answered |

This compares two setups as you would actually run them, not two models under identical settings.
Every entry records which model answered, so baseline runs answered by the Mistral backup are visible.

## How the result is decided (fixed before the trial)

**Main measure: the paired difference per run.** For each run where both analysts answered and every
prediction has been graded:

- each analyst's score for that run is the average result of its predictions;
- an analyst that made no prediction scores 0 for that run (it stayed in cash, which is allowed);
- the difference is Claude's score minus the baseline's.

Pairing removes most of the market's mood swings from the comparison: a bad week for crypto hurts
both analysts on the same runs.

**Decision rule.** The verdict stays "in progress" until **120 paired runs have finished** (about a
month of runs; a run finishes when its longest prediction, up to 30 days, has been graded). Then:

- **Claude ahead:** the 95% confidence interval of the mean difference is entirely above zero.
- **Baseline ahead:** the interval is entirely below zero.
- **No clear difference:** the interval includes zero. This is a real result, not a failure: it
  would mean $100 a year buys nicer prose but no measurable edge.

**Why 120.** Assume the per-run difference varies by about 4 percentage points from run to run (a
guess; the trial will measure the real figure). With 120 runs the 95% interval is then about
±0.7 points wide, enough to see a difference of roughly 0.7% per prediction. Fewer runs could only
detect large differences, which are unlikely here.

**Also reported, but not used for the verdict:**

- hit rate and average result for each analyst over the same runs;
- **calibration:** does each analyst's high-conviction calls (7 or more) beat its low ones (6 or less)?
  The prompt asks both for calibrated conviction;
- **head to head:** when both called the same asset in the same run, how often they agreed, and
  when they disagreed, who was right;
- **reliability:** how often Claude's call failed;
- **cost:** real tokens and dollars, from the API's usage counts.

## Claude's paper accounts

Added on 26 December 2026, after the trial began. At first nothing traded on Claude's predictions.
Now two paper accounts do, so you can watch what following Claude would have earned. **They play no
part in the verdict:** the measure and the 120-run rule above are unchanged, and Claude is never shown
the accounts' results.

| Session | Trades | Agents |
|---|---|---|
| `claude-crypto` | The same 10 coins as the free model's `news` session, on hourly bars | Long and short, long only, and buy and hold |
| `claude-stocks` | The same 8 tickers as the free model's `stocks` session, on daily bars | Long and short, and buy and hold |

Each agent starts with $10,000 of paper money and pays the same fees (0.10%) and slippage (0.05%) as the
free model's. The trading settings are the same too: only conviction 5 or higher is traded, a 10/10 call
gets 30% of the account, and a call is dropped if the price moves 8% against it.

Three things to know before comparing them with the free model's accounts:

- **Different start dates.** The free model's accounts opened in November 2026. Compare returns only
  from 26 December 2026 onwards.
- **Claude trades less.** About half of its first 29 predictions had conviction 4, below the limit. The
  limit stays the same for both models, because loosening it for one would favour it.
- **One rule differs for now.** Claude's accounts act on a call once it has been written. The free model's
  still run older code that, when it replays history, can act on a call from when its run started, a few
  minutes earlier ([known issues](azure-deployment.md#7-known-issues)).

They run in their own service, `live-claude`, with their own session folder and candle database. To create them:

```bash
docker compose run --rm live-claude python -m sandbox live start claude-crypto \
    --symbols BTCUSDT ETHUSDT SOLUSDT XRPUSDT BNBUSDT DOGEUSDT HYPEUSDT ADAUSDT LINKUSDT SUIUSDT \
    --agents news_trader news_trader:allow_short=0 buy_and_hold \
    --db /app/data/market-claude.db --live-dir /app/data/live-claude --results /app/results
docker compose run --rm live-claude python -m sandbox live start claude-stocks --source tiingo \
    --symbols SPY QQQ NVDA AAPL MSFT TSLA COIN MSTR --agents news_trader buy_and_hold \
    --db /app/data/market-claude.db --live-dir /app/data/live-claude --results /app/results
docker compose up -d --no-deps live-claude
```

## Limits, stated up front

- **Runs aren't fully independent.** Runs 6 hours apart see similar news and overlapping price moves,
  so the confidence interval is somewhat narrower than it should be. Treat a result near the edge
  with caution.
- **One market period.** Two months may all be one kind of market (a steady trend, say). A result
  from a calm month may not hold in a crash.
- **One prompt.** Both analysts get a prompt that was written and tuned for the free model. Claude
  might do better with a prompt written for it. The trial tests the swap as it stands.
- **Settings differ** (effort, reply limit), as shown above. That's deliberate: it's the realistic
  choice between the two setups.
- **No lookahead.** Claude's training data ends in June 2026, and every briefing in the trial is
  from December 2026 or later, so it can't know what happened next. The same is true of the baseline.
- **Paper results.** Grading uses real prices, but no real trades are placed. Real execution would cost
  more at the margins.

## Running it

The `research` service in `docker-compose.yml` already has the trial switched on. Until an
Anthropic key is present it skips Claude at no cost and logs
`shadow trial: waiting for ANTHROPIC_API_KEY in .env`.

To start the trial on the server (details in [azure-deployment.md](azure-deployment.md#6-day-to-day)):

```bash
# 0. Deploy an image with this code and copy the updated docker-compose.yml to the server
# 1. Add the key to the server's .env yourself (never commit it)
ssh <vm> 'nano ~/trading_sandbox/.env'                      # add: ANTHROPIC_API_KEY=...
# 2. Recreate the research container so it reads the new .env
ssh <vm> 'cd ~/trading_sandbox && docker compose up -d --force-recreate research'
# 3. Watch the next run (within 6 hours)
ssh <vm> 'cd ~/trading_sandbox && docker compose logs -f research'
```

Then, at any time:

```bash
python -m sandbox research compare      # grades both journals, prints the summary
```

That writes `results/research-trial.json`, with every figure above. It's also updated
automatically after each run. Locally, `python -m sandbox research once --shadow-provider anthropic`
runs one paired run (it spends about $0.07).

To read Claude's predictions, open the dashboard's **Research** page and switch from "Free model" to
"Claude". The totals there cover each model's whole record, which start at different times, so they
don't decide the trial. Only the paired comparison above does.

Files the trial writes:

| File | What it holds |
|---|---|
| `data/research/shadow-journal.jsonl` | Every Claude run: its predictions, the prices at that moment, which model answered, tokens and cost. Append-only |
| `results/research-shadow-scorecard.json` | Claude's predictions, graded |
| `results/research-trial.json` | The paired comparison and the current verdict |

## Results

*No results yet.*

| | |
|---|---|
| Trial started | – |
| Paired runs / finished | – |
| Claude failures | – |
| Baseline: hit rate, average result | – |
| Claude: hit rate, average result | – |
| Paired difference (95% interval) | – |
| Verdict | in progress |
| Claude spend | – |

## Timeline

- **16 December 2026:** trial designed, built and tested; decision rule written down. Waiting for
  the API key.
- **22 December 2026:** deployed to the server, API key added and tested with one call that isn't part
  of the trial. Hypothesis written down before the first paired run.
- **26 December 2026:** Claude given its own paper accounts, after 18 of its runs and with none of its
  predictions graded yet. The decision rule is unchanged.
