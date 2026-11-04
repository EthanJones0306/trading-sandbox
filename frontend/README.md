# Results dashboard

React + TypeScript + Recharts front end for the sandbox's results API (`sandbox/server.py`).

## Use it

```bash
cd frontend
npm install
npm run build                    # writes frontend/dist
cd .. && python -m sandbox serve # serves dist and the API on http://127.0.0.1:8765
```

## Develop

```bash
python -m sandbox serve          # API on 127.0.0.1:8765 (from the project root)
cd frontend && npm run dev       # http://localhost:5173, proxies /api to the API
```

Point the dev server at another API with `SANDBOX_API=http://127.0.0.1:9000 npm run dev`.

`npm test` runs the unit tests for the data utilities (`src/lib`); `npm run typecheck` runs TypeScript alone.

## Live sessions

Results files from live sessions (`results/live-<name>.json`, written by `python -m sandbox live run`) carry a
`live` status block. The dashboard lists them first with a LIVE badge and their status, and their run page adds a
status card (last bar, next-bar countdown, latest prices, issues). A session counts as **stale** when it has not
been updated for two bars plus five minutes, which usually means the runner stopped. Live run pages and the runs
list re-fetch every 60 seconds while the tab is visible, keeping chart selections. Until the first bar closes, a
live run shows only the status card and when to expect results.

To run the dashboard and the live runner in Docker, see [`docs/docker.md`](../docs/docker.md).
