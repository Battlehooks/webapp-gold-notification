# Signal validation plan

Status: **Phases 1 and 3 implemented 2026-12-02**; Phase 2 is still plan. Written
2026-12-01.

Phase 1 lives in `services/market-data/app/backtest.py`, `tests/test_backtest.py`,
`tests/fixtures/`, and the generated `docs/signal-validation-report.md`. Where the
implementation departs from this plan, see [As built](#as-built-2026-12-02) at the end
of Phase 1.

This plan closes the gap left by [`signal-research.md`](signal-research.md): the evidence
behind the BUY/SELL/WAIT rule was produced by scripts that lived in a session temp
directory and were never committed. Today the only thing defending the rule is a
document. After this plan, the evidence is reproducible, enforced in CI, and shown to
users.

It follows from two facts already established in that document:

- The rule has **no demonstrated predictive edge**. On 2017–2026 data BUY days
  underperformed a random day on BTC, ETH and SOL at every horizon tested. The
  surviving 200-day gate reduces downside tails; it does not raise average returns.
- `test_signals.py` is a **behavior** suite, not an accuracy suite. It proves the rule
  does what its docstring says. It says nothing about whether a BUY is a good decision.

So the goal is not "prove the model is accurate." It is: **prove the decision is not
misleading, and keep proving it on every change.**

## Non-goals

- Not optimising thresholds to make BUY look good. The research already showed that
  path produces in-sample fiction.
- Not adding an ML model. The walk-forward pass had negative R² on every asset.
- Not replacing the user-facing disclaimer. The plan adds evidence next to the signal;
  it does not turn the app into advice.

## Phase 1 — Committed backtest harness (highest value)

Turn the retro into something CI can run. This is the layer that answers "is this
legit."

### Method

- **Point-in-time replay.** For each evaluable day *t*, build the frame from closes up
  to and including *t* only, and run the existing `compute_stats` /
  `compute_rule_signal` path unchanged. No reimplementation of the rule, so the
  backtest cannot drift from production.
- **Warm-up.** Skip days before the 260-day window needed by the 200-day gate, so the
  backtest is judging the rule as deployed, not a partial version of it.
- **Act on the next quote.** Enter at day *t + 1*, not at *t*. Pay the sell price on
  entry and receive the buyback price on exit, so the real spread is inside every
  number. This also removes the "we knew the close before we acted" problem.
- **Baseline.** Every metric is reported next to the same metric for *all* days. Gold
  and crypto drift upward; without a baseline, a 55% BUY up-rate looks like skill when
  the market did it.
- **Horizons.** 7, 30 and 90 days, matching the published tables.
- **Overlapping windows.** Windows overlap by construction, so confidence intervals
  come from a block bootstrap, not a naive standard error. This is the difference
  between an honest interval and a fake one.

### Metrics per source and per signal

| Metric | Why |
|---|---|
| Sample count | A 12-sample "60% win rate" must not read as evidence |
| Up-rate | The most interpretable hit rate |
| Median and p10 | Fat tails; the mean lies, as the retro notes |
| Mean | Kept for continuity with the published tables |
| Share worse than −20% | The exact claim the 200-day gate makes |
| Edge vs baseline | Separates the rule from market drift |
| Block-bootstrap CI | Honest uncertainty around every headline number |

### Assertions

These are the tests that make the plan real. Each one encodes a claim already made in
the docstring or the research doc.

1. **No lookahead.** Scramble every price after day *t*; the signal and reasons for *t*
   must be identical. If this ever fails, no other number in the report is trustworthy.
2. **Gate integrity.** Replay the full history; BUY must never appear where price is
   below a falling 200-day average.
3. **Tail claim holds.** On frozen BTC and ETH history, the share of BUY days worse
   than −20% over 30 days stays at or below the documented 4.5% / 18.6% within a stated
   tolerance.
4. **No silent alpha claim.** BUY edge versus baseline stays within the documented band.
   A threshold tweak that quietly turns the rule into a losing strategy fails the build.
5. **Docs match the harness.** The published table is reproduced from a committed
   dataset within tolerance. Documentation and code can no longer drift apart.

### Determinism

CI must not call Binance or Indodax. Commit a compressed daily-close fixture per source
(a few thousand rows; well under a megabyte). The fixture is generated from the seeded
database once, then reviewed like any other test asset. Live-data runs stay a separate,
opt-in command.

### Deliverables

- A backtest module in `services/market-data/app/` exposing a replay function and a
  small CLI that prints the report tables.
- A test module covering the five assertions, using the committed fixture.
- The fixture file(s) under `services/market-data/tests/`.
- A short "how to reproduce" section appended to `signal-research.md`.

### Acceptance criteria

- `python -m unittest discover -s tests` passes offline in under a minute.
- The five assertions above exist and fail if the corresponding behavior regresses.
- The harness reproduces the published BTC/ETH/SOL/GOLD edge and tail tables within
  stated tolerance.
- No production endpoint or UI changes in this phase.

**Effort:** about half a day. **Risk:** low; it only adds code and fixtures.

### As built (2026-12-02)

Four deviations from the text above, each forced by something the plan assumed:

- **The fixture is Indodax/Pegadaian, not Binance.** The harness validates the market
  the app trades. The Binance/PAXG tables stay in `signal-research.md` as the
  long-history cross-check, so assertion 5 reproduces the *Indodax* report, not the
  Binance tables.
- **"The real spread is inside every number" was false for backfilled history.**
  `seed_signal_history.py` writes `buyback = sell` for crypto, so `--cost-bps`
  (default 40 per round trip) charges each side explicitly. Pegadaian keeps its real
  jual/beli spread on top.
- **Assertions 3–5 are change detectors.** There was no measured band to encode:
  the published tails were Binance numbers, and the tail threshold in assertion 3 was
  a claim about different data. `tests/fixtures/expected_metrics.json` freezes the
  Indodax values (±1.5 pp tails, ±0.5 pp means, fixture sha256), and the report test
  compares the committed markdown byte for byte. A move fails until someone refreezes
  and says why.
- **Gated-versus-ungated came for free.** The replay calls `compute_rule_signal` a
  second time with `long_trend` stripped, so the report shows the gate's effect
  without duplicating the rule.

Additions the plan did not ask for but the numbers required: episode counts next to
day counts, block-bootstrap CIs with block length = horizon, and an explicit
`n/a` when a source produced no BUY days instead of a blank cell.

## Phase 2 — Golden-file regression tests

Freeze one known price history and snapshot every feature, signal and reason for a set
of decision days.

- Purpose: detect accidental behavior drift instantly, without re-deriving the whole
  backtest on every commit.
- Limit: it cannot say the model is right, only that its output changed. A snapshot
  diff is a prompt to re-run Phase 1 and update the research doc, not a bug by itself.
- Add a line to the PR template: "signal snapshot changed — attach the updated backtest
  table."

**Effort:** about two hours. **Risk:** low.

## Phase 3 — Live calibration and user-facing evidence

The backtest is in-sample: the thresholds were tuned on that same history. Only
forward-recorded signals can show whether the deployed rule holds up.

- Record one row per source per day in a new `signal_history` table owned by
  market-data, capturing the signal, the feature snapshot and the date. Do not write on
  every `/signals` poll; a daily close snapshot is enough and stays cheap.
- A scoring job joins each row to the price at *as_of + horizon* and stores the realized
  forward return. Only data that existed after the decision is used.
- Extend the signal endpoint with an `evidence` block: sample count, up-rate, median and
  tail-loss rate, each beside its baseline.
- Surface it in the UI next to the signal tag, per asset: "30d history: 812 BUY days,
  52% up, median +0.4%, baseline 54%." The user sees the base rate instead of trusting
  a bare label.
- Keep the existing "not financial advice" line. Evidence and disclaimer are different
  jobs.

### Acceptance criteria

- Signals are recorded once per source per day, deduplicated.
- Scoring only uses prices dated after the decision.
- The asset page shows a base rate and a sample size, or an explicit "not enough
  history yet" — never an invented percentage.
- A source with no historical edge says so, per the research doc, rather than showing a
  neutral-looking BUY.

**Effort:** one to two days, mostly schema, job and UI wiring. **Risk:** medium; it
touches the API shape and the asset page.

### As built (2026-12-02)

- `signal_history` stores one row per source for the last completed UTC day, at
  startup and daily at 00:10 UTC. Idempotent on `(source, as_of)`. A day the service
  missed stays a gap; it is not reconstructed from stored prices, because that would
  be another in-sample number.
- Scoring is done on read in `app/evidence.py`: each row is joined to the first close
  at or after `as_of + 30d`, within a 3-day tolerance, and charged the same 40 bps as
  the backtest. The baseline is every day in the same window, not every signal day, so
  a persistent label cannot look good just by being common.
- `/signals` and `/signals/{source}` carry an `evidence` block with two clearly
  separate sources: `historical` (the frozen `app/evidence.json` artifact, in-sample)
  and `live` (the forward record, empty until 20 windows close).
- The asset page prints both under "Why BUY". With no closed windows it says
  "collecting (n/20)" instead of inventing a percentage.
- Phase 2 (golden files) remains open.

## What "accurate" means per label

A three-way label has no single accuracy number. The plan scores each action on its own
terms:

- **BUY** — forward return above zero after the spread, plus a tail-loss rate no worse
  than baseline. Precision is the share of BUY days that did not lose.
- **SELL** — opportunity cost. A positive forward return after a SELL means the advice
  cost the user money. The research suggests this is a real failure mode on crypto.
- **WAIT** — roughly neutral versus baseline. It is a default, not a prediction, so it
  is scored as "no worse than acting."

If a true accuracy figure is ever wanted, the rule must emit a **calibrated
probability** ("68% chance of a positive 30-day return") scored with Brier score or
log-loss. Until then, report base rates and intervals, never "accuracy: 72%."

## Open decisions

1. **Fixture source.** Real seeded daily closes (more credible, larger diff) versus a
   synthetic-but-realistic series (small, but only tests mechanics). Recommendation:
   real, for the four sources with long history.
2. **Tolerances.** Tail and edge claims need explicit numeric tolerances before the
   tests can be written. Recommendation: ±1.5 pp on tail shares, ±0.5 pp on edge, both
   reviewed when the fixture is refreshed.
3. **Where Phase 1 runs.** Local `unittest` only, or also the deploy pipeline. It is
   fast and offline, so the pipeline is cheap; confirm before wiring it in.
4. **IndoGold.** Six days of history cannot support any of this. Leave it out of the
   backtest and let Phase 3 report "not enough history," matching the existing WAIT
   behavior.

## Sequencing

Phase 1 first, on its own. It is cheap, low-risk, and converts the retro from a claim
into an enforced test. Phase 2 rides on the fixture from Phase 1. Phase 3 is a separate
change with a UI review and can wait until the harness has run for a few weeks.

## Done means

A reviewer can clone the repo, run the test suite offline, and see the same evidence
tables as the research doc, with the five assertions guarding them. A user can open an
asset and see the historical base rate for that asset's signal, next to the signal
itself. Nobody has to take either claim on faith.
