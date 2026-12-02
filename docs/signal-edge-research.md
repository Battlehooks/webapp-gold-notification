# Can a simple BUY rule beat buying any day?

Written 2026-12-02. Companion to [`signal-research.md`](signal-research.md) and
[`signal-validation-report.md`](signal-validation-report.md).

## Question

The deployed rule has no demonstrated edge: on the Indodax fixture, BUY days
underperform a random day at 7 and 30 days on BTC, ETH and SOL. Knowing that is
useful only if it leads somewhere, so this is the first pass at the "somewhere":
**does any simple, explainable rule beat "buy any day" on data it was not chosen
on?**

## Method, fixed before the numbers

- Data: the committed fixture (`tests/fixtures/daily_closes.csv.gz`), the same
  closes the backtest and the asset page use.
- Entry is the next day's close, exit is `horizon` days later, 40 bps charged on
  each side.
- Seven pre-registered candidates, no free parameters: `always` (baseline),
  `above_sma200`, `above_rising_sma200`, `momentum_30d` (30-day return > 0),
  `dip_in_uptrend` (below the 200-day average while it rises), `rsi_oversold`
  (RSI-14 < 30), `rsi_overbought` (RSI-14 > 70).
- The last 30% of each source's history is the holdout. The first 70% was
  available while the candidates were chosen. The decision uses the holdout
  column only.
- A candidate is judged on mean forward return minus the same-period all-days
  mean. `n` is printed next to every number.

Reproduce: `python scripts/research_signal_edge.py --horizon 30`.

## Result, 30-day holdout

| Source | Rule | Days | Mean | Up | Tail < -20% | Edge |
|---|---|---:|---:|---:|---:|---:|
| BTC | any day | 1064 | 1.87% | 53.7% | 5.1% | — |
| BTC | above 200d | 690 | 2.08% | 51.4% | 3.6% | +0.21 |
| BTC | above rising 200d | 647 | 0.90% | 49.3% | 3.4% | −0.97 |
| BTC | momentum 30d | 640 | 2.03% | 50.6% | 5.0% | +0.16 |
| BTC | dip in uptrend | 94 | 2.37% | 55.3% | 0.0% | +0.50 |
| BTC | RSI < 30 | 98 | −1.12% | 45.9% | 7.1% | −2.99 |
| BTC | RSI > 70 | 232 | 5.99% | 57.3% | 3.4% | **+4.12** |
| ETH | any day | 989 | −0.15% | 43.8% | 15.6% | — |
| ETH | above 200d | 455 | −4.52% | 33.0% | 17.1% | −4.37 |
| ETH | above rising 200d | 364 | −7.18% | 25.8% | 18.1% | −7.03 |
| ETH | momentum 30d | 476 | 1.51% | 48.5% | 9.0% | +1.66 |
| ETH | dip in uptrend | 131 | −11.10% | 22.1% | 24.4% | −10.95 |
| ETH | RSI < 30 | 122 | −6.86% | 29.5% | 23.8% | −6.71 |
| ETH | RSI > 70 | 180 | 5.31% | 57.8% | 7.8% | **+5.46** |
| SOL | any day | 524 | −2.02% | 46.6% | 19.8% | — |
| SOL | above 200d | 183 | −5.69% | 43.2% | 35.5% | −3.67 |
| SOL | above rising 200d | 116 | −17.56% | 13.8% | 56.0% | −15.54 |
| SOL | momentum 30d | 261 | −4.58% | 39.8% | 23.8% | −2.56 |
| SOL | dip in uptrend | 25 | −11.74% | 0.0% | 4.0% | −9.72 |
| SOL | RSI < 30 | 81 | −6.96% | 33.3% | 22.2% | −4.94 |
| SOL | RSI > 70 | 63 | −11.07% | 33.3% | 38.1% | **−9.05** |

## Do the other horizons change the verdict?

No.

- `RSI > 70` is the only candidate positive on BTC and ETH at every horizon:
  +1.14 / +2.71 pp at 7d, +4.12 / +5.46 at 30d, +2.38 / +5.02 at 90d. It is
  negative on SOL every time (−1.44 / −9.05 / −17.67).
- `above_rising_sma200` is negative on all three sources at 30d and 90d. The
  trend filter that the deployed gate is built on does not select good buying
  days; it selects fewer bad ones on BTC.
- The largest cell, BTC `dip_in_uptrend` at 90d (+21.18 pp, 94 days), is the
  clearest overfitting trap in the table: ETH is −11.99 and SOL is −27.46 on
  the same rule.
- Every rule that looks good is describing the last few years of one market.
  BTC and ETH were in a bull regime; SOL was not.

## What this means

1. **No candidate should ship.** There is no rule here that is positive on two
   sources and not negative on the third, let alone stable across horizons.
2. **The SELL finding has a mirror.** Overbought days keep rising on BTC and
   ETH. That is why the deployed SELL label has negative value: it is selling
   momentum, and momentum paid in these two markets.
3. **`above_rising_sma200` is not a buy filter.** The deployed 200-day gate is
   justified as a downside guard on BTC (tail 8.2% → 2.6%), not as an edge.
   This table is consistent with that: it does not pick winners.

## Limits

- The holdout is 30% of the same history the candidates came from. It is a
  guard against picking the best decade, not a true out-of-sample test. Only
  the forward record (`signal_history`) is that.
- One price per day, close-only, fixed 40 bps. Real fills and spreads differ.
- Crypto only: three sources, one asset class, mostly one regime.
- Seven candidates is small, but each additional candidate raises the chance
  that one looks good by luck. That is why they were fixed first.

## What would make us ship a rule

All four, in advance:

1. Positive on at least two of BTC, ETH, SOL in the holdout.
2. Not negative on the third.
3. Present at 7, 30 and 90 days, not one horizon only.
4. Still positive in the forward record after deploy.

Until then the product claim stays what it is now: the label, the base rate
beside it, and an honest "collecting" line until the forward record exists.
