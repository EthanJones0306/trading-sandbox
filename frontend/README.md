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
