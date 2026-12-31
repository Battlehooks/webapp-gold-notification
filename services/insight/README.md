# Insight Service

Explains the Market Data Service's already-decided BUY/SELL/WAIT signal in plain
language (LLM via SumoPod, grounded in real numbers + optional news headlines), and
answers follow-up questions through a tool-equipped chat agent. Never re-decides the
signal — ported directly from the root project's invariant (see `trend_summary.py`'s
docstring): news and the LLM only ever explain, never override.

Calls the Market Data Service over HTTP for stats — never touches its database.

## Run standalone

```bash
python -m venv .venv && .venv/Scripts/activate
pip install -r requirements.txt
# secrets live in the shared .env (from .env.example):
# SUMOPOD_API_KEY at minimum; GNEWS/TAVILY optional
uvicorn app.main:app --reload --port 8002
```

Requires the Market Data Service running and reachable at `MARKET_DATA_URL` with at
least a little price history, or `/narrate` and the chat tools will 404/error.

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Liveness check |
| POST | `/narrate` `{group, banner?}` | Fetch stats from Market Data, LLM-explain, persist, return the full narration |
| GET | `/analysis/{group}` | Last saved narration for a group |
| GET | `/analysis/{group}/history?limit=2` | Newest-first saved runs (1–20); the web app diffs the two newest for "since the previous run" |
| GET | `/why-moved?display=BTC&pct=-6.2` | Tavily-backed one-line "why" for a specific move |
| POST | `/chat` `{chat_id, message, context?}` | Tool-equipped Q&A reply, grounded in the latest analysis + rolling per-chat history. `chat_id` ≤64 chars, `message` ≤2000 chars, optional `context` ≤4000 chars (e.g. the user's holdings), injected for that turn only and never stored. Returns 429 with `Retry-After` when a limit is hit (see [Limits](#limits)) |

## Limits

`/chat` is the only LLM-backed endpoint reachable through Caddy. It has two caps, set by three variables:

| Variable | Default | Meaning |
|---|---|---|
| `CHAT_RATE_LIMIT_PER_CLIENT` | 10 | Accepted questions per client within the window |
| `CHAT_RATE_LIMIT_WINDOW_SECONDS` | 600 | Length of that sliding window, in seconds |
| `CHAT_RATE_LIMIT_PER_DAY` | 300 | Accepted questions across all clients per UTC day |

The client is identified by the rightmost entry of the last `X-Forwarded-For` header line, which Caddy writes itself, so a visitor cannot choose a new bucket by sending that header. IPv6 addresses count per /64, so rotating addresses inside one network does not help. An IPv4-mapped IPv6 address counts as its IPv4 address. Without a usable header, the connection's peer address is used.

Over a limit the service returns 429 with a `detail` message and a `Retry-After` header in seconds. Rejected requests take no quota, and requests that fail validation (422) take none either.

The counters are kept in memory, so they reset when the service restarts. They assume the single uvicorn worker in the Dockerfile; a second worker would get its own budget.

Through Caddy, `/narrate` and the API docs (`/docs`, `/redoc`, `/openapi.json`) return 404. The Market Data Service's API docs are hidden the same way. The service itself still serves all of them on the compose network and on its local port (8002).

## Tests

From `services/insight`, with the venv from [Run standalone](#run-standalone) active:

```bash
python -m unittest discover -s tests -v
```

The tests call `app.main:app` directly as an ASGI app, with no HTTP client library. They replace the chat limiter with one built from explicit numbers and a fake clock, so the environment defaults do not matter. They also patch out network calls, so the suite never reaches SumoPod, news or Market Data.
