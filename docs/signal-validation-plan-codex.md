# BUY, SELL, and WAIT signal validation plan

This plan tests whether following the app’s rule-based signals improves a user's outcome after trading costs. The first evaluation covers **BTC/IDR on Indodax over 30 calendar days**. Freeze the signal version, evaluation window, position size, trade eligibility, cost assumptions, and scoring rules before reviewing results.

## Why this test is needed

The [signal unit tests](../services/market-data/tests/test_signals.py) verify how the [production rule](../services/market-data/app/signals.py#L138) behaves. The [existing simulator](../services/market-data/app/simulation.py#L64) evaluates buying or holding across historical dates regardless of which signal fired. The [research notes](signal-research.md#evidence) report that the older crypto BUY rule lagged the average entry day and that the downtrend gate reduced severe losses in the research sample. Use those dates to reproduce the findings. Use an untouched time period or prospectively recorded signals to validate the selected rule independently.

## How to score each signal

| Signal | Starting position | Comparison at 30 days |
| --- | --- | --- |
| BUY | Cash | Buy at the first eligible ask after the signal and liquidate at the horizon. Compare the ending cash after spread and fees with keeping the same amount in cash. |
| SELL | Existing BTC position | Sell at the first eligible bid after the signal. Compare ending cash after fees with holding the same position and liquidating at the horizon. |
| WAIT | Cash or existing BTC | Keep the current position. Record insufficient-data WAITs as abstentions. Evaluate blocked BUYs against the same rule with the downtrend gate disabled. |

Use consistent size, liquidation conventions, and quote deadlines across comparisons. Keep a call pending until its window matures. If an eligible quote is missing, record the call as ungradable. Track repeated alerts so overlapping calls from the same market move don’t inflate the evidence.

## Implementation

1. **Build a reproducible historical replay.** Run the same rule as the [production signal endpoint](../services/market-data/app/main.py#L88), in chronological order, using only inputs available when each decision was made. Keep rule and lookahead tests in CI with fixed inputs. For example, changing quotes after a decision must leave that decision and its reasons unchanged. The [Indodax backfill](../scripts/seed_signal_history.py#L111) copies the close into both quote fields. Label close-based outcomes as modeled and document assumptions about spread, fees, and execution timing. Use observed quotes where available to estimate execution separately.
2. **Start a forward test with no real orders.** Record signals as issued, with the rule version, decision timestamp, input cutoff, and reason. Capture subsequent quotes and score calls as they mature. Fix in advance how the strategy handles another alert during an open position or an active evaluation window. Keep prospective results distinct from historical replay results.
3. **Produce a validation report.** Show the asset, venue, time period, horizon, scoreable BUY and SELL counts, distinct decision episodes, and pending, ungradable, and abstention counts. Report median net advantage, the share of calls that beat their comparator, and uncertainty that accounts for overlapping windows. Compare the strategy’s net return and maximum drawdown with buy-and-hold and cash from the same starting capital. Compare the gated and ungated rules on severe 30-day losses and the number of BUYs each issues.

## What users should see

Once the report has enough distinct completed decisions, show the measured outcomes beside the signal with their sample size, dates, and 30-day horizon. Show **Insufficient evidence** when observations are too sparse. Display indicator votes as reasons for the signal. A success probability would require a defined outcome and independent calibration.

## Review and verification

Both Astra reviewers approved the revised approach after the scoring comparisons, fixed horizon, and distinction between reconstructed and forward-recorded evidence were specified. All 42 existing signal and simulator tests passed locally. The full market-data suite could not complete because the local Python environment lacked FastAPI for the watchlist tests. The strategy’s performance remains to be evaluated.
