# Market Data Service

Ingests Pegadaian and IndoGold (Antam retail) gold and BTC/ETH/SOL (Indodax) prices on its own internal
schedule (APScheduler, not host cron) and computes a deterministic BUY/SELL/WAIT signal
from historical price data only — no LLM, no news, ported directly from the root
project's `trend_summary.py` stats engine. Owns its own SQLite file; nothing else in
this system reads it except through this API.

## Run standalone

```bash
python -m venv .venv && .venv/Scripts/activate   # or source .venv/bin/activate
pip install -r requirements.txt
# secrets live in the shared .env (from .env.example) -- none needed here
uvicorn app.main:app --reload --port 8001
```

Docs at http://localhost:8001/docs. Give it a minute or two after startup for the 1-min
crypto job to log its first points; signal endpoints return 404 until there's at least
one data point.

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Liveness check |
| GET | `/sources` | Known sources + which groups they belong to |
| GET | `/prices/{source}?days=30&max_points=` | Time series for frontend charts. Optional `max_points` (≥2) keeps the last row of each of N equal time buckets -- crypto logs every minute, so always pass it from the UI |
| GET | `/signals/{source}?days=30` | Stats + BUY/SELL/WAIT for one source |
| GET | `/signals?group=crypto\|gold&days=30` | Stats + signal for every source in a group |
| GET | `/latest` | Newest stored sell *and* buyback per source (the Notification service's push alerts judge profit at buyback) |
| GET | `/sudden-move-check` | Biggest BTC/ETH/SOL move right now if ≥5% in the last hour, else `null`. Stateless — the caller (Notification service) tracks cooldown. |
| GET | `/decomposition/{source}?days=60` | Splits a gold (`pegadaian` or `indogold`) IDR move into gold-in-USD vs rupiah, using the `usdt` source (USDT/IDR) as the USD/IDR stand-in. Windows `7d` and `30d`; `null` when history is too short. `days` is 8–120. |
| GET | `/simulate/{source}?horizon_days=30&lookback_days=365&paths=2000` | What-if engine. Replays every past `horizon_days` hold (buy at sell, exit at buyback; or buyback-to-buyback for an existing position) and bootstraps a forward projection from daily returns. Percentages only; the UI scales them by the user's rupiah or quantity. |

The `usdt` source (USDT/IDR from Indodax) is in the `fx` group. It is used by the decomposition endpoint, not by the crypto group.

## Caching and load

`/prices`, `/signals`, `/evidence`, `/decomposition` and `/simulate` keep each response in
process for up to 30 seconds, counted from the moment the data was read. Identical requests
that arrive together share one computation. A new price therefore shows up within 30 seconds.
Errors are never cached, and `/health`, `/latest`, `/sudden-move-check` and the watchlist are
not cached at all. The cache holds at most 256 responses and 16 MB (`app/cache.py`).

On Postgres the service uses at most 10 connections. A request waits up to 5 seconds for a free
one, then gets a 503 with `Retry-After`. Run a single uvicorn worker: each worker would
start its own ingestion scheduler, cache and connection pool.

## Signal rule and history

The signal is three mean-reversion votes (30-day percentile, price vs 30-day average,
RSI-14) with two BUY-side gates: 7-day RSI momentum, and the long-term regime. The
regime gate withholds BUY when price is below a falling 200-day average; price below a
*rising* 200-day average is treated as a pullback and left alone. SELL is never gated.

Because the 200-day average needs 200 closes plus a 20-day slope, `/signals` and
`/signals/{source}` load `SIGNAL_TREND_HISTORY_DAYS` (260) daily closes. The 30-day
statistics stay pinned to the last 30. The extra fields are `sma_200`,
`price_vs_sma200_pct`, `sma200_slope_pct` and `long_trend`.

`scripts/seed_signal_history.py` backfills daily closes for this window from Indodax
(btc/eth/sol/usdt) and Pegadaian's chart API (pegadaian). It is a dry run unless
`--apply` is passed, skips days already stored, and `--refresh-live` inserts one
current tick per source afterwards, because `previous_price()` orders by `id`.

Evidence, open items and the retro: [docs/signal-research.md](../../docs/signal-research.md).

## Pluang watchlist

`GET /watchlist/assets` lists the starter instruments and their latest available daily observation.
`GET /watchlist/assets/{asset_id}/history?days=90` returns a single provider and price
type per chart, with up to 365 calendar days of observations. The frontend shows
the source, price basis and session date. Watchlist observations are stored separately
from trading quotes, holdings and alerts.

Each listed asset carries `signal`: the label, reasons and number of daily prices from the
same rule as the main sources (`compute_signals` in `app/watchlist.py`), cached for 30 seconds.
A quote newer than the last close counts as today's close. `signal` is null without daily
history, and for mutual funds: a money-market NAV only climbs, so the rule would always say
SELL. These signals have no published backtest and are not recorded in the track record.

When Indodax is enabled, Market Data also fetches a single batch of tickers every
minute for USDC, XRP, PAXG and XAUT. It stores the last trade, bid and ask with the
sample time, retains two days of minute quotes and shows the latest two hours
in the watchlist. The 90-day chart uses the separate daily candle series.

Run the following examples from the repository root using the Market Data Python
environment. The command previews changes by default. Add `--apply` to import
after checking coverage and confirming the configured database is the intended target.

```sh
python scripts/backfill_watchlist.py crypto-usdc --api indodax
python scripts/backfill_watchlist.py idx-bbca --csv bbca.csv --provider "Data provider" --price-type close --sessions idx-sessions.csv
python scripts/backfill_watchlist.py mf-bdkm --csv bdkm.csv --provider "Fund provider" --price-type nav
```

- Supply authorized CSV files with the header `session_date,value`, ISO dates,
  and values in the catalog's native currency and unit. Use daily unadjusted closes
  for equities, `nav` for the exact fund share class, and `midpoint` or
  `purchase-close` for Pluang Digital Gold, as appropriate to the source.
- Use `--sessions` with a CSV containing one `session_date` column for exact
  exchange-session coverage. Without it, exchange and fund gap counts use a weekday
  estimate. Use `--first-session YYYY-MM-DD` for a known start after the requested
  window. Imports exclude the asset's current local date and preserve missing dates.
- Set `WATCHLIST_INDODAX_ENABLED=1` only after confirming storage and public display
  rights for the four IDR candle series. For CoinGecko indicative EURI data, set
  `WATCHLIST_COINGECKO_ENABLED=1` and `WATCHLIST_COINGECKO_DEMO_KEY` when the Demo
  plan covers the intended display and retention. Preview with
  `python scripts/backfill_watchlist.py crypto-euri --api coingecko`. Enabled
  providers refresh daily at 01:15 UTC and at startup: Indodax the last 365 completed days,
  so the signal has enough history, and CoinGecko the last seven.
- For forward-only collection, set `WATCHLIST_START_DATE=YYYY-MM-DD` to the
  first session date to collect. Scheduled refreshes and manual imports respect
  that date. A crypto candle for that date first becomes eligible after midnight UTC.
- With a Compose-only SQLite database, run the script inside Market Data after copying
  it to `/app/backfill_watchlist.py` with `docker compose cp`. Copy authorized input
  files to the container before referencing their paths as well.

### Yahoo Finance (EURI, IDX stocks, US stocks/ETFs)

Opt-in with `WATCHLIST_YAHOO_ENABLED=1`. Yahoo's chart endpoint is unofficial and its
terms restrict redistribution and public display, so confirm the rights before
enabling it, the same caveat as Indodax.

- Prices are stored in IDR. USD closes (EURI, AAPL, NVDA, VOO, VT, BNDX) are multiplied
  by the live `USDIDR=X` rate from Yahoo. The US assets are catalogued in IDR.
- Daily closes refresh at 06:00 UTC for the last 90 completed days, subject to
  `WATCHLIST_START_DATE`.
- Minute quotes refresh every 5 minutes. Yahoo keeps only about seven days of 1-minute
  history. The service retains two days of quotes and shows the latest two hours.
- Yahoo gives no bid or ask, so bid and ask are stored equal to the last price.
- Requests are staggered two seconds apart. Each call retries up to four attempts on
  connection errors, HTTP 429 and HTTP 5xx, because Yahoo intermittently resets connections.
- `quote_provider` on each asset and on the history response names the quote source:
  Indodax for USDC, XRP, PAXG and XAUT, Yahoo Finance otherwise.

### Coverage at implementation

The Indodax dry run returned 90 of 90 daily candles for USDC, XRP, PAXG and XAUT,
covering 2026-08-29 through 2026-11-26 UTC. No rows were written in that check.
EURI, the equities and ETFs, Pluang Digital Gold, and the mutual fund await an
authorized source or file. Before publishing prices, apply and rerun at least
one approved series and keep its coverage report with the rollout checks.
