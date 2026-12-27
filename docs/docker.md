# Running with Docker

These services share one image (`trading-sandbox:local`):

| Service | What it does |
| --- | --- |
| `dashboard` | `python -m sandbox serve` on http://127.0.0.1:8765 (bound to localhost only), reading `./results` read-only; it writes only your paper-trade ledger in `./data/manual` |
| `live` | `python -m sandbox live run --all`: runs every live session, writing `./data` and `./results` |
| `live-claude` | The same runner for Claude's own paper accounts: it reads Claude's predictions and keeps its sessions in `./data/live-claude` ([claude-trial.md](claude-trial.md#claudes-paper-accounts)) |
| `research` | `python -m sandbox research run`: the news research analyst, every 6 hours (needs LLM keys in `.env`) |
| `polymarket` | `python -m sandbox polymarket run`: Polymarket paper bets every hour (no account needed) |

## Prerequisites

- Docker with Compose v2.24+ (Docker Desktop on macOS, or Docker Engine + the compose plugin on Linux).
- **Linux only:** the containers run as a non-root user (default UID/GID 1000). If your user is not 1000,
  build with your IDs so the containers can write to `./data` and `./results` and the files stay yours:

  ```bash
  export SANDBOX_UID=$(id -u) SANDBOX_GID=$(id -g)   # or put both lines in .env
  mkdir -p data/live results                          # create them as you, not as root
  ```

  On macOS, Docker Desktop maps file ownership for you; nothing to do.

## Start

```bash
docker compose up -d --build
```

Open http://127.0.0.1:8765. Live sessions are listed first, with their status; their pages refresh every minute.

## Create a live session

With the stack running, create it inside the `live` container, so only one container uses the candle
database at a time:

```bash
docker compose exec live python -m sandbox live start main \
    --symbols BTCUSDT ETHUSDT SOLUSDT \
    --agents buy_and_hold dual_momentum swarm "swarm:allocator=momentum" \
    --db /app/data/market.db --live-dir /app/data/live --results /app/results
```

For US stocks and ETFs on daily Tiingo bars, add `--source tiingo` (see the README's "Live stock sessions"):

```bash
docker compose exec live python -m sandbox live start stocks --source tiingo \
    --symbols SPY QQQ NVDA AAPL MSFT TSLA COIN MSTR \
    --agents buy_and_hold "sma_trend:fast_days=50,slow_days=200" news_trader --warmup-days 400 \
    --db /app/data/market.db --live-dir /app/data/live --results /app/results
```

The runner picks up new or replaced sessions within about 5 minutes; `docker compose restart live` picks them up at
once. If an LLM agent's calls stopped (for example, a free quota ran out), the dashboard's live card says so;
`docker compose restart live` retries. Follow the runner with:

```bash
docker compose logs -f live
```

## Stop

```bash
docker compose down        # stops both; the live runner exits cleanly on SIGTERM (90 s grace)
```

## API keys

Copy `.env.example` to `.env` and fill in what you need. [api-keys.md](api-keys.md) explains each key, its free
tier and how much of the limit this project uses.

LLM agents and allocators read their keys (`ANTHROPIC_API_KEY`, …) from the environment. Put them in `.env` in
the project root; the `live` service loads it if it exists (it is optional). `.env` is never copied into the
image (`.dockerignore`). The dashboard gets only `TIINGO_API_KEY`, for live stock prices on the Ethan's trades page. Docker treats `$` in `.env` values as the start of a
variable, so if a key contains `$`, put the value in single quotes (`NAME='ab$cd'`).

## Where data lives

Everything stays on the host, bind-mounted into the containers:

- `./data` → `/app/data`: the candle database (`market.db`), the LLM response cache (`llm_cache/`) and live
  session state (`live/`).
- `./results` → `/app/results`: results files, including `live-<name>.json` for each live session.

The image holds only the code and the built dashboard, so rebuilding or removing it loses nothing.

## Backtests

Run them locally as before (see the README), or in the container, writing to the same folders:

```bash
docker compose run --rm live python -m sandbox run --symbols BTCUSDT ETHUSDT --interval 1h \
    --start 2025-01-01 --end 2026-01-01 --agents buy_and_hold dual_momentum --out results/my-run.json
```

(`data/market.db` and `results/` are relative to `/app`, the working directory, so the defaults land in the mounts.)

## After code changes

The code and the dashboard are baked into the image, so rebuild after changing either:

```bash
docker compose up -d --build
```
