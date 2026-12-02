# Signal research, rule change, and retro

Notes for the BUY/SELL/WAIT signal work: what the data said, what we changed, how it
was deployed, what is still open, and what we would do differently. Written 2026-11-30.

The code is `services/market-data/app/signals.py` (`compute_stats` and
`compute_rule_signal`). Tests are `services/market-data/tests/test_signals.py` (behaviour)
and `tests/test_backtest.py` (accuracy, on a committed fixture). Deployed commit:
`787b514` (prod checkout `~/webapp-gold-notification`).

## TL;DR

- "Cheap" alone is not a BUY. On 2017–2026 data, BUY days underperformed a random day
  at 7/30/90 days on BTC, ETH and SOL.
- No model built from the technical features could predict forward returns
  out-of-sample (negative R² on every asset).
- One change survived: **do not say BUY when price is below a falling 200-day
  average.** It does not improve average returns; it cuts the downside tail.
- We backfilled daily history from the same upstreams the app already uses, so the
  200-day average can actually be computed live.
- Everything is deployed. Current live state: crypto and gold read WAIT because they
  are all below a falling 200-day average.

## The rule

Votes (unchanged): 30-day percentile rank, price vs 30-day average, RSI-14.
Score ≥ 2 is a BUY candidate, ≤ −2 a SELL. The price-vs-average band is per-source
(`PRICE_VS_AVG_THRESHOLD_PCT`).

Gates on the BUY side only (SELL is never gated):

| Gate | Condition | Effect |
|---|---|---|
| Momentum | RSI-14 fell ≥ 5 points over 7 days | BUY → WAIT |
| Saturation | Flat momentum, RSI ≤ 30, 50d downtrend | treated as falling → WAIT |
| **Long-term regime** | **price < SMA200 and SMA200 20-day slope < 0** | **BUY → WAIT** |

The long-term gate is deliberately narrow:

| Situation | BUY allowed? |
|---|---|
| Price above the 200-day average | yes (gate never fires) |
| Price below, but the 200-day average is still rising | yes — "pullback in an uptrend" |
| Price below **and** the 200-day average is falling | no — "confirmed long-term downtrend" |

Being allowed is not the same as BUY: you still need two of the three cheap votes and
momentum that is not falling.

Constants: `SIGNAL_TREND_HISTORY_DAYS = 260`, `SMA_LONG_TERM_DAYS = 200`,
`SMA_LONG_TERM_SLOPE_LOOKBACK_DAYS = 20`.

New fields on every signal: `sma_200`, `price_vs_sma200_pct`, `sma200_slope_pct`,
`long_trend` (`up` / `down` / `flat` / `null`). The asset page shows a
"Long-term (200d)" card, and says "bear market — BUY blocked" when it is down.

## Evidence

### Long-history backtest

Binance daily UTC via `data-api.binance.vision` (PAXG as the gold proxy):
BTC/ETH 3,393 days (2017-08-17 → 2026-11-30), SOL 2,303, PAXG 2,286.

Edge of a signal's days versus the baseline mean forward return, in percentage points:

| Asset | CURR 7d | CURR 30d | CURR 90d |
|---|---:|---:|---:|
| BTC | −1.63 | −3.45 | −11.35 |
| ETH | −1.69 | −3.08 | −11.43 |
| SOL | −3.88 | −11.38 | −16.91 |
| GOLD | +0.10 | +0.34 | −2.58 |

The old rule was worse than a random day at every horizon on crypto.

### Downside, 30-day forward

| | Baseline < −20% | Old rule < −20% |
|---|---:|---:|
| BTC | 9.5% | 10.1% |
| ETH | 16.1% | 23.0% |
| SOL | 20.1% | 26.3% |

The old rule did not reduce crashes — it slightly increased them on ETH and SOL.

### ML pass (leakage-free walk-forward)

Walk-forward folds (730-day minimum train, 180-day test), ~30 features (returns at
1–90d, RSI-7/14 and slopes, SMA 20/50/100/200 distances and slopes, percentile ranks,
ATR, volatility, drawdowns, MACD histogram).

| Asset | Ridge OOS R² | Ridge direction vs baseline | HGB OOS R² |
|---|---:|---|---:|
| BTC | −0.34 | 54.7% vs 54.2% | −0.50 |
| ETH | −0.75 | 49.7% vs 53.6% | −0.47 |
| SOL | −0.58 | 53.2% vs 50.5% | −0.73 |
| GOLD | −0.60 | 43.1% vs 64.9% | −0.29 |

Negative R² everywhere, direction no better than the base rate. The only stable
pattern was the IC of trend-distance features (further above the 200-day average →
lower forward 30-day return, same sign in 86–100% of folds) — but the decile table is
non-monotonic and driven by fat right tails, so it is not tradeable as-is.

### What actually looked consistent

Gold, above a rising 200-day average, 30-day forward: mean +2.04%, up-rate 61.1%,
p10 −3.9 (baseline +1.02%, 56.0%, −4.9). Crypto had no equivalent: medians were
negative in almost every bucket and up-rates were near a coin flip.

### Effect of the gate

| | Old rule | With the gate |
|---|---:|---:|
| BTC 30d chance of < −20% | 10.1% | **4.5%** |
| BTC 30d p10 outcome | −20.0% | −16.0% |
| ETH 30d chance of < −20% | 23.0% | **18.6%** |
| BTC 90d chance of < −20% | 19.1% | **12.3%** |
| BTC 30d mean | +1.28% | +1.31% |
| ETH 30d mean | +2.22% | +0.50% |
| SOL 30d mean | +1.11% | +4.84% |

Read this as risk reduction, not alpha. Returns are a wash.

### Indodax replay (committed fixture)

The same rule, replayed day by day on the fixture the tests run on (Indodax
closes, Pegadaian for gold, 40 bps round trip), is in
[`signal-validation-report.md`](signal-validation-report.md). Two things differ
from the Binance tables above, and both matter:

- Direction agrees: BUY edge versus a random day is negative on BTC, ETH and SOL
  at 7 and 30 days, by 1–10 pp.
- The gate is a BTC-sized risk cut, not a universal one. BTC's 30-day share worse
  than −20% falls 8.2% → 2.6%; on ETH it moves 25.3% → 21.8%, still above the
  16.1% baseline. Treat "the gate roughly halves the tail" as a BTC statement.

Pegadaian has only 359 closes, so after the 260-day warm-up 68 days are
evaluable and the gate blocked BUY throughout; its rows are context, not
evidence. Gold's long-history evidence remains the PAXG run above.

## Data backfill

`scripts/seed_signal_history.py` (dry run default, `--apply` writes, `--refresh-live`
inserts one current tick per source afterwards).

| Source | Before | After | History from | Upstream |
|---|---:|---:|---|---|
| btc | 141d | 3,651d | 2016-12-02 | Indodax daily candles |
| eth | 141d | 3,399d | 2017-08-11 | Indodax daily candles |
| sol | 140d | 1,846d | 2021-11-11 | Indodax daily candles |
| usdt | 65d | 3,021d | 2018-08-24 | Indodax daily candles |
| pegadaian | 140d | 360d | 2025-12-06 | Pegadaian chart API (its max) |
| indogold | 6d | 6d | — | no history endpoint |

11,649 rows inserted into the production Postgres. Crypto uses the same exchange the
live jobs poll, and candle close vs live ticker matched within 0.2%. Pegadaian's API
serves the same IDR/gram units. Recomputing SMA50 from the merged series matched the
live value to 0.02%, so the old and new rows join without a seam.

## Deployment

- `a81b434` added the 7-day momentum gate and trend features.
- `787b514` added the long-term regime gate, the 260-day window, the UI card, tests
  and the backfill script. Prod is running this commit.
- The VPS pipeline was run by hand (`PROD_SKIP_STAGING_GATE=1 ./scripts/vm-ci.sh run prod`)
  because staging has never been bootstrapped: market-data 70 tests OK, frontend
  built, swap healthy, public check OK.
- Verified live: BTC/ETH/SOL/pegadaian `long_trend=down`, signals WAIT, new bundle
  served, all three services health 200.

## Open items

1. **IndoGold has no public daily history.** Six days is not enough for any long
   average, so it reports WAIT with "not enough history". Decide whether to drop it
   from the crypto group or leave it.
2. **`vm-ci.sh` exports a two-host `SITE_ADDRESS`**, and `docker-compose.vps.yml`
   turns it into `ACCOUNT_ORIGIN=https://host1, host2`, which Node's `new URL()`
   rejects. Notification crash-loops on the next rebuild. Fix by exporting only the
   first host (or by splitting `SITE_ADDRESS` and `ACCOUNT_ORIGIN`).
3. **`previous_price()` orders by `id`, not `fetched_at`.** A backfill inserts old
   days with new ids, so `/latest` can point at an old row until the next live tick.
   `--refresh-live` works around it; the real fix is
   `ORDER BY fetched_at DESC, id DESC`.
4. **Staging is not bootstrapped** (`vm-ci.timer` inactive, `~/webapp-gold-staging`
   missing), so the prod staging gate is always skipped.
5. **Rollback tags reference pruned images** after a rebuild, so the automatic
   rollback-tag step can abort. Keep the `deploy-<sha>` tags.

## Retro

### What worked

- **Testing the longest history available.** The 1,100-day run looked survivable; nine
  years showed the rule was negative at every horizon. Short samples were flattering.
- **Looking at tails, not just means.** Crypto returns are fat-tailed: a positive mean
  can hide a worse chance of a large loss. Up-rate, median and p10 were the useful
  metrics.
- **Refusing to ship the 7/30/90 feature sets.** The horizon-matched rules did not
  survive walk-forward, so they stayed out.
- **Backfilling from the same upstream.** No scale seam, no proxy, verified against
  the live value before and after.
- **One narrow change.** The gate is small enough to explain in a sentence and to
  test directly.

### What did not work

- **The original premise.** "Cheap = BUY" is a mean-reversion bet that does not pay on
  crypto over nine years.
- **Trend filters as a return play.** Making trend a BUY filter lowers returns; it only
  helps as a downside guard, which is how it is used now.
- **The ML detour as a predictor.** It was valuable as a falsification test, but it
  produced no model worth shipping. That is a result, not a failure.
- **Assuming CI was running.** It was never installed; discovering that mid-deploy
  cost most of the wall-clock time.

### Lessons

1. Measure what the user cares about. The goal was "don't say BUY in a downtrend", not
   "maximise mean return", so the gate was judged on tail risk.
2. Crypto averages are dominated by a few huge rallies. Report median and up-rate next
   to the mean, or the mean will lie.
3. Asset class matters more than horizon. Gold rewards dips inside an uptrend; crypto
   does not reward dip-buying at all.
4. Check data availability before designing a rule. A 200-day average is useless if the
   service only holds 120 days.
5. Write the test for the boundary you assume. One test assumed 220 points was too few
   for a 20-step slope; it is exactly enough.
6. Order-by-id "latest" queries are a trap when importing history. Prefer timestamps.
7. Deploy scripts that inline a host list into a URL will break the first consumer that
   parses it as a URL.

## Reproducing

```bash
# Backfill (dry run first; --apply to write; --refresh-live restores /latest)
python scripts/seed_signal_history.py --only btc eth sol usdt --days 4000
python scripts/seed_signal_history.py --only pegadaian --days 400
python scripts/seed_signal_history.py --apply --refresh-live

# Tests
cd services/market-data && python -m unittest discover -s tests -v
```

The research scripts (`fetch_long.py`, `backtest_horizons.py`, `backtest_tails.py`,
`ml_features.py`, `candidate_rule.py`) lived in the session temp directory and were
not committed; they are small pandas/sklearn scripts and are easy to recreate from the
tables above.

### Rule search

`python scripts/research_signal_edge.py --horizon 30` runs the pre-registered
holdout check for simple BUY rules. Results and the ship criteria are in
[`signal-edge-research.md`](signal-edge-research.md); the short version is that
nothing survives.

### Backtest harness

`services/market-data/app/backtest.py` replays the deployed rule through
`compute_stats` unchanged: one point-in-time 260-day window per day, entered at the
next day's `sell`, exited at `buyback`, with a trading cost on each side. It writes
[`signal-validation-report.md`](signal-validation-report.md).

```bash
cd services/market-data
python -m app.backtest                               # print the report
python -m app.backtest --write-expected --write-doc  # refreeze + regenerate the doc
python -m unittest discover -s tests -v              # assertions
```

The fixture is committed at `tests/fixtures/daily_closes.csv.gz` and is regenerated
with `python scripts/export_signal_fixture.py`. That changes its hash, and
`tests/test_backtest.py` fails until the expectations and the report are refrozen in
the same commit — deliberately, so a fixture refresh can never move the published
numbers without a review.
