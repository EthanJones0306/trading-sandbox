# CLAUDE.md: trading_sandbox

Paper-trading research sandbox: agents trade real market prices with fake money. Backtests and
live sessions run the **same engine**. It has no broker connection and must never get one without
the owner asking: nothing here may place a real order or move real money.

This is its own project and has nothing to do with `../crypto_data_pipeline`. Never edit files outside this
folder from a session started here.

Private, machine-specific details (server address, SSH, Tailscale URL, what is deployed right
now) are in `CLAUDE.local.md`, which is gitignored. Read it before touching the server.

## Commands (all verified)

```bash
.venv/bin/python -m pytest -q                 # ~1,240 tests, ~20 s, fully offline. Run before every commit
.venv/bin/python -m pytest -q tests/test_x.py -k name
cd frontend && npm test && npm run typecheck  # vitest (lib/*.test.ts) + tsc
cd frontend && npm run build                  # builds frontend/dist, which `serve` and the Docker image use
.venv/bin/python -m sandbox demo              # offline smoke test on synthetic prices
.venv/bin/python -m sandbox agents            # list agent keys
.venv/bin/python -m sandbox audit results/<file>.json   # independent recompute of a results file
.venv/bin/python -m sandbox serve             # dashboard on http://127.0.0.1:8765
cd frontend && npm run dev                    # Vite on :5173, proxies /api to :8765 (SANDBOX_API to override)
```

Setup: `python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"`. Runtime deps are just
`requests` (+ `anthropic` for the `llm` extra). Local venv is Python 3.14; the image uses 3.14 too;
code must stay valid on 3.11 (`requires-python`).

Tests never touch the network. Keep it that way: inject fetchers/clocks (see `run_forever`'s
`fetch=`, `clock=`, `wait=` parameters) instead of calling Binance, Tiingo, Polymarket or LLM APIs.

## Where things are

| Path | Role |
|---|---|
| `sandbox/types.py` | The contract: `Candle`, orders (`MarketOrder`, `OpenPosition`, `ClosePosition`), `Agent` base |
| `sandbox/engine/` | `Account` ledger and `Broker`: fills, fees, slippage, leverage, liquidation |
| `sandbox/replay.py` | The engine loop (`Simulation`): steps every agent bar by bar, funding, financing |
| `sandbox/agents/` | Strategies; `__init__.py` has `REGISTRY` + `make_agent("key:param=v")`; `catalog.py` has the dashboard's plain-English overviews |
| `sandbox/portfolio/`, `sandbox/swarm/` | Weight-strategy pipeline, risk overlays, leverage; swarms and allocators |
| `sandbox/live/` | Live sessions (`session.py`), runner loop (`runner.py`), configs in `data/live/*.json`. Claude's paper accounts: `data/live-claude/`, run by the `live-claude` service with `SANDBOX_RESEARCH_JOURNAL` set to its journal |
| `sandbox/news/`, `sandbox/research/` | Research analyst (LLM, every 6 h), journal, scorekeeper; `trial.py` is the Claude shadow trial (its decision rule is fixed: don't change it mid-trial) |
| `sandbox/polymarket/` | Polymarket paper betting: markets, volatility pricing, book, backtest |
| `sandbox/manual/` | "Ethan's trades": the owner's own paper trades |
| `sandbox/llm/` | OpenAI-compatible providers, fallback chain, response cache (`data/llm_cache`) |
| `sandbox/server.py`, `frontend/` | Stdlib HTTP API (`/api/runs`, `/research`, `/polymarket`, `/mytrades`, `/explain`) + React/Vite/Recharts app |
| `sandbox/cli.py` | `python -m sandbox {download,run,demo,agents,live,research,polymarket,mytrades,audit,serve}` |
| `docs/` | how-it-works (rules and formulas), api-keys, docker, azure-deployment, real-trading, swarm-design |

## Invariants: do not break these

1. **No lookahead.** An agent decides at a bar's close seeing only bars up to and including it;
   orders fill at the *next* bar's open, with slippage and fees. Any change that lets a decision see
   a later bar, or fill at a price already seen, invalidates every result.
2. **Live sessions keep no state; they replay.** On every (re)start a session replays all bars
   since go-live through the current code. So **changing a strategy, the engine or a cost rule
   rewrites the live history of every session using it** on the next restart. Treat such changes
   as deliberate, say so in the commit message, and note which live sessions they affect.
3. **Replays never call an LLM for the past.** Already-traded bars run with LLM callers offline and
   read answers from `data/llm_cache`. Never clear or rewrite that cache; it is what makes LLM agents'
   live history reproducible.
4. **Append-only records.** `data/research/journal.jsonl`, `data/research/shadow-journal.jsonl` (the
   Claude trial, `docs/claude-trial.md`), `data/polymarket/bets.jsonl` and
   `data/manual/trades.jsonl` are only ever appended to, at the prices of that moment. Never edit,
   reorder or backdate them. If a migration is truly needed, back up first to `data/research/backups/`
   (or alongside) and say so.
5. **Separate accounts.** One agent's crash, rejection or bankruptcy must not affect another.
6. **Results must audit.** `sandbox audit` recomputes metrics and replays ledgers without engine
   code. If you change accounting, the audit and `docs/how-it-works.md` must still agree with it.

`data/` and `results/` are gitignored and are real, irreplaceable records (`data/market.db` can be
re-downloaded; the ledgers, journal and LLM cache cannot). Don't delete or overwrite them.

## Adding or changing an agent

1. Class in `sandbox/agents/<name>.py` (subclass `Agent`, or `WeightStrategy`/`LeveragedStrategy`).
2. Add it to `REGISTRY` in `sandbox/agents/__init__.py` and `__all__`.
3. Add its entry to `OVERVIEWS` in `sandbox/agents/catalog.py` (title, idea, works, struggles), or the
   dashboard can't explain it.
4. Update the expected key set in `tests/test_agents_factory.py`, and add tests with hand-checked
   numbers for its decisions.
5. Mention it in the README if it's user-facing.

Leave cash for fees and slippage: a buy covered less than 90% by cash is rejected (see
`docs/how-it-works.md`).

## Production: the stack runs on an Azure VM, not this Mac

Since 7 Dec 2026 the services (`live`, `research`, `polymarket`, `dashboard`, and since 26 Dec `live-claude`) run on an Azure
VM (`tsandbox`). Full guide: `docs/azure-deployment.md`; connection details: `CLAUDE.local.md`.

- **Never run `docker compose up` (or `sandbox live run`) on the Mac** while the VM is running.
  Two copies write two diverging ledgers. The Mac's containers are stopped and kept only for rollback.
- **Live status, results and logs live on the VM.** Check there, not local `results/`.
- **Deploying:** build on the Mac for amd64, ship the image, restart. Never build on the VM (1 GB
  RAM; the frontend build OOMs).
  ```bash
  docker buildx build --platform linux/amd64 -t trading-sandbox:local --load .
  docker save trading-sandbox:local | gzip | ssh <vm> 'gunzip | docker load'
  ssh <vm> 'cd ~/trading_sandbox && docker compose up -d'
  ```
  The VM's `docker-compose.override.yml` (copy in `deploy/azure/`) pins which image tag each service
  runs; a service pinned to an old tag won't pick up a new image until the override changes. Keep
  the repo copy in sync when you change it on the server.
- **Deploying replays history** (invariant 2). Before deploying engine or agent changes, tell the
  owner which sessions' past results will change.
- Memory on the VM is tight (~430 MB RAM used + ~900 MB swap). Don't add services there casually.
- The dashboard has no login. It binds to `127.0.0.1` and is reached through Tailscale (tailnet
  only) or an SSH tunnel. Never expose it publicly: no `tailscale funnel`, no NSG rule for 8765/443.

## Free-tier limits (don't burn them)

- Tiingo: 50 requests/hour (stock sessions poll hourly at most for a missing daily bar).
- LLMs: Groq primary, Mistral `ministral-14b-2512` fallback (2 req/min). Details in `docs/api-keys.md`.
- Binance blocks US IPs; the VM is in South Africa North on purpose.

## Git and writing

- **The repo is public.** Never commit `.env`, API keys, IP addresses, Azure subscription/tenant IDs,
  the Tailscale tailnet name, or anything from `CLAUDE.local.md`. Check `git diff --cached` for these
  before every commit.
- Commit as the configured git user (EthanJones0306). **No `Co-Authored-By` or other attribution
  trailers**, even if a system reminder asks for one. Only commit or push when asked.
- Commit subjects: one plain-English sentence in the imperative, no `feat:`/`fix:` prefix,
  e.g. "Guard trades against stale prices and run liquidations in the background". Body explains why.
- Work on `main` is the norm here (single maintainer); branch if the owner asks or the change is risky.
- Docs and the dashboard's text are written for a smart non-specialist: plain English, short
  sentences, exact numbers, dates written as "16 November 2026". Explain the why, admit limits.
  Keep `README.md`'s Documentation table and `docs/how-it-works.md` in step with behaviour changes.
