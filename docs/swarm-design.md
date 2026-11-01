# Swarm design: specialist strategies + an allocator

Status: built (sandbox/swarm/), with the proposed defaults. The Claude allocator is tested offline;
its first live run is waiting on an API key.

## Goal

Test one question: **can Claude add value by deciding how much to trust each strategy, rather than by reading
prices itself?**

Today's leaderboard (Jan 2025–Oct 2026) already shows big differences between strategies (dual momentum +46%,
mean reversion −70%), and which one works changes with the market. An allocator that shifts money toward the
strategies that suit current conditions could beat any single strategy. It could also just add noise and fees.
The design is built so we can tell which.

## How it works

```
                    every day                                    every week (default)
 ┌──────────────────────────────────────┐            ┌───────────────────────────────────┐
 │ Specialists (existing strategies)    │  reports   │ Allocator                         │
 │  dual_momentum   → weights per asset │ ─────────▶ │  equal | momentum | claude        │
 │  vol_target_trend→ weights per asset │            │  → share of capital per specialist│
 │  macd_trend      → ...               │            └───────────────┬───────────────────┘
 │  ...                                 │                            │ allocation (held until next decision)
 │ + a shadow track record for each     │                            ▼
 └──────────────────────────────────────┘     combined weights = Σ allocation_k × specialist_k weights
                                                               │
                                       shared risk overlays (cap, vol target, breaker) → rebalance → orders
```

1. **Specialists** are the existing weight strategies. Every day each one says what it would hold. They don't
   trade.
2. **Shadow track records.** For each specialist, the swarm keeps a simulated equity curve. It applies that
   specialist's own weights to real price moves, minus estimated trading costs, without placing orders. That gives
   every specialist a live record (returns, volatility, drawdown, turnover) using only past data.
3. **The allocator** decides what share of capital each specialist gets, with anything unallocated held as cash.
   It decides weekly by default. In between, the allocation stays fixed while specialists keep updating their
   weights daily.
4. **Combine.** The final target for each asset is the allocation-weighted sum of the specialists' targets. For
   example, 60% to dual momentum (holding 50% BTC) plus 40% to MACD trend (holding 33% BTC) gives 30% + 13% = 43%
   BTC.
5. **One account.** The combined targets go through the same risk overlays and order sizing as every other agent.
   When one specialist wants to buy what another wants to sell, the trades net out, so the swarm pays one set of
   fees, not one per specialist.

The swarm is itself one agent (a `WeightStrategy`) on the leaderboard, so it competes on equal terms.

## Allocators

| Allocator | Rule | Why it's there |
|---|---|---|
| `equal` | Same share for every specialist | The bar to beat: a plain ensemble with no judgement |
| `momentum` | Weight specialists by trailing 30-day shadow Sharpe; top 3, zero if negative | A simple rule-based "smart" allocator; Claude must beat this too |
| `claude` | Claude reads the reports and chooses the shares | What we're testing |

**What Claude sees at each decision** (a compact prompt, roughly 2–3k tokens):

- **Each specialist:**
  - its name and a one-line description of its rule (e.g. "holds the 2 best 30-day performers if positive")
  - the weights it wants right now
  - its shadow record: return over 7/30/90 days, volatility, drawdown, turnover
- **The market:** the same anonymized per-asset summary the current `llm` agent gets (assets as ASSET_A/B/C,
  prices indexed to 100, no dates).
- **The portfolio:** its value, and its own last three allocations with a short note on how each worked out.

**What Claude returns** (JSON schema): a share per specialist (0–1, total ≤ 1, the rest cash) and a one-or-two-
sentence rationale. The swarm validates it the same way `parse_decision` does: unknown names are ignored,
weights are clipped, and a total above 1 is scaled down.

Strategy names stay visible. Knowing that "momentum tends to work in crypto trends" is general knowledge, not a
leak of what happened. Asset names, price levels and dates stay hidden, as now.

## Reuse and refactoring

- **Claude plumbing moves into a shared helper** (`sandbox/llm/`). This covers request building, the response
  cache, `max_calls`, fallbacks, refusals, disabling on persistent errors, and token and cost accounting. Both the
  current `llm` agent and the Claude allocator use it. The `llm` agent's requests must stay byte-identical so
  existing cached replies keep working, and a test will check that.
- **Specialists are reused unchanged.** The swarm calls their `target_weights` on its daily decision bars. Each
  specialist keeps its own state (e.g. RSI hysteresis) because the swarm holds its own instances.
- **Risk overlays apply only to the combined book**, never inside each specialist, so a cap means the same thing
  for the swarm as for any agent.

## Command line

```bash
python -m sandbox run ... --agents swarm:allocator=equal swarm:allocator=momentum \
    "swarm:allocator=claude,allocate_every_days=7,max_drawdown=0.2" \
    --swarm-specialists dual_momentum vol_target_trend macd_trend sma_trend rsi_reversion bollinger_reversion risk_parity inverse_vol
```

`--swarm-specialists` defaults to all eight weight strategies, including the weak ones, so the allocator has to
learn to avoid them. Results record each decision's allocation, rationale, and the shadow records it saw.

## How we'll judge it

Run on **Jul–Oct 2026** (after Claude Opus 5.5's training cutoff), plus Jan 2025–Oct 2026 for the rule-based
versions:

| Comparison | Question |
|---|---|
| `swarm:claude` vs `swarm:equal` | Does Claude's judgement beat a plain ensemble? |
| `swarm:claude` vs `swarm:momentum` | Does it beat a simple rule that chases what's working? |
| `swarm:claude` vs best single specialist | Is allocation better than just picking the winner in hindsight? |
| `swarm:claude` vs `llm` (Claude trading directly) | Is Claude better as an allocator than as a trader? |

All figures are after fees, on the same risk settings. A single 4-month period is a weak test, so treat a win as
a reason to run walk-forward tests, not as proof.

**Cost:** weekly decisions over Jul–Oct is about 17 Claude calls, under $1 by estimate. Daily is about 115 calls,
a few dollars. Replies are cached, so re-runs are free.

## Build plan

1. **Swarm core:** shadow records, combiner, `equal` and `momentum` allocators, CLI spec. Tests: combined weights,
   cost-adjusted shadow returns, no lookahead, nets trades into one book, determinism.
2. **Shared Claude helper**, extracted from `llm`, with a test that its requests are unchanged.
3. **Claude allocator** on the helper. Tests use the fake client, as for `llm`.
4. **Independent review**, then the comparison runs above.

Steps 1 and 2 touch different files and can be built in parallel; step 3 needs both.

## Decisions for you

| Question | Proposed default |
|---|---|
| Specialist roster | All 8 weight strategies, including the weak ones |
| Allocator cadence | Weekly (`allocate_every_days=7`); daily is an option |
| Does Claude see raw market data too, or only the specialists' reports? | Both, kept compact |
| Cap per specialist | None by default; optional `max_specialist=0.5` |

## Later, not in this build

- **LLM specialists:** Claude in a role (e.g. "risk manager" or "regime analyst") as one of the specialists.
- **Debate:** several Claude allocators with different instructions, combined.
- **Shadow records that include fees by asset**, or a specialist being retired after a long losing streak.
