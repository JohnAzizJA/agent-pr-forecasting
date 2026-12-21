# Backend

The web app's API, built with FastAPI. It reads its settings through `core.config` (so `.env` must be set
up as `CONTRIBUTING.md` says) and serves the frontend in `app/frontend/`.

## Run

From the repository root, after `make install`:

```
uv run uvicorn backend.main:app --reload --port 8000
```

Then open http://localhost:8000/api/health, or http://localhost:8000/docs for every endpoint.

## Endpoints

Every endpoint lives under `/api` (`API_PREFIX`), the same path the frontend calls.

| Endpoint | Answer |
|---|---|
| `GET /api/health` | `{"status": "ok", "data_revision": "<AIDev revision>"}`, or `{"status": "config_error", "detail": "..."}` when `.env` is missing a setting or `AIDEV_BASE` is not a folder (the log says which). The backend keeps running either way. |

## Add an endpoint

Add it to the `/api` router inside `create_app()` in `src/backend/main.py` (or a router it includes), and
add a test in `tests/` using `fastapi.testclient.TestClient` with fake settings, as
`tests/test_backend_health.py` does. Read models only through their `predict()` and `rules_for()`.
`make lint` and `make test` cover this folder.
