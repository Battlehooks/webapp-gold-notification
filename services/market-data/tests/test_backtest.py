"""The five assertions that make the backtest evidence rather than a claim.

The replay runs once per process (about half a minute) and every test shares
it. The frozen numbers live in `tests/fixtures/expected_metrics.json`; when a
change moves them past tolerance, refreeze deliberately with

    python -m app.backtest --write-expected --write-doc

and say why in the PR. A moved number is not automatically a bug, but it is
always a decision.

Run from services/market-data:
    python -m unittest discover -s tests -v
"""
import json
import unittest

import numpy as np
import pandas as pd

from app import backtest, signals


class _Harness:
    """One replay, shared by every test in this module."""

    df = None
    replay_df = None
    summary = None

    @classmethod
    def load(cls) -> None:
        if cls.df is not None:
            return
        cls.df = backtest.load_fixture(backtest.DEFAULT_FIXTURE)
        sources = backtest.BACKTEST_SOURCES
        frames = [
            backtest.replay(cls.df, source, backtest.HORIZONS, backtest.COST_BPS).assign(
                source=source
            )
            for source in sources
        ]
        cls.replay_df = pd.concat(frames, ignore_index=True)
        cls.summary = backtest.summarise(
            cls.df,
            cls.replay_df,
            sources,
            backtest.HORIZONS,
            backtest.COST_BPS,
            backtest.fixture_sha256(backtest.DEFAULT_FIXTURE),
        )


class _BacktestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _Harness.load()


class NoLookaheadTests(_BacktestCase):
    """If these fail, nothing else in the report is trustworthy."""

    def test_window_stops_at_the_decision_day(self):
        rows = _Harness.df[_Harness.df["source"] == "btc"].reset_index(drop=True)
        day = rows["day"].iloc[2000]
        window = backtest.window_at(rows, day)
        self.assertEqual(len(window), backtest.WARMUP_DAYS)
        self.assertLessEqual(window["day"].max(), day)

    def test_scrambling_future_prices_leaves_the_signal_alone(self):
        rows = _Harness.df[_Harness.df["source"] == "btc"].reset_index(drop=True)
        buys = _Harness.replay_df[
            (_Harness.replay_df["source"] == "btc")
            & (_Harness.replay_df["signal"] == "BUY")
        ]
        self.assertGreater(len(buys), 0, "fixture no longer produces a BTC BUY to test")
        day = buys["day"].iloc[0]

        clean = backtest.window_at(rows, day)
        before = signals.compute_stats(clean)["btc"]
        self.assertEqual(before["signal"], "BUY")

        scrambled = rows.copy()
        future = scrambled["day"] > day
        self.assertGreater(int(future.sum()), 0)
        rng = np.random.default_rng(11)
        scrambled.loc[future, "sell"] = rng.uniform(1.0, 1e7, size=int(future.sum()))
        scrambled.loc[future, "buyback"] = scrambled.loc[future, "sell"]
        after = signals.compute_stats(backtest.window_at(scrambled, day))["btc"]

        self.assertEqual(before["signal"], after["signal"])
        self.assertEqual(before["signal_reasons"], after["signal_reasons"])


class GateIntegrityTests(_BacktestCase):
    """The 200-day gate must hold on every run, and it must be the reason the
    BUY disappeared -- otherwise the test passes for the wrong reason."""

    def test_no_buy_while_price_is_below_a_falling_200_day_average(self):
        offenders = _Harness.replay_df[
            (_Harness.replay_df["long_trend"] == "down")
            & (_Harness.replay_df["signal"] == "BUY")
        ]
        self.assertEqual(
            len(offenders), 0, offenders.head().to_string()
        )

    def test_the_gate_is_what_withholds_the_buy(self):
        blocked = _Harness.replay_df[
            (_Harness.replay_df["long_trend"] == "down")
            & (_Harness.replay_df["ungated"] == "BUY")
        ]
        self.assertGreater(len(blocked), 0, "gate never fired; test is vacuous")
        self.assertTrue((blocked["signal"] != "BUY").all())

    def test_gate_cuts_the_btc_downside_tail(self):
        block = _Harness.summary["sources"]["btc"]["horizons"]["30"]
        gated = block["gated"]["BUY"]["tail_loss_rate"]
        ungated = block["ungated"]["BUY"]["tail_loss_rate"]
        self.assertLess(gated, ungated)


class CostModelTests(_BacktestCase):
    def test_charging_a_cost_lowers_every_return(self):
        # The fixture is close-only for crypto, so this is the only thing that
        # stops the report from being a zero-friction backtest.
        df = _Harness.df
        small = df[(df["source"] == "btc") & (df["day"] < pd.Timestamp("2018-06-01"))]
        free = backtest.replay(small, "btc", horizons=(7,), cost_bps=0)
        paid = backtest.replay(small, "btc", horizons=(7,), cost_bps=200)
        self.assertGreater(len(free), 50)

        merged = free.merge(paid, on="day", suffixes=("_free", "_paid"))
        self.assertTrue(
            (merged["fwd_pct_free"] > merged["fwd_pct_paid"]).all(),
            "a 200 bps round trip must cost something on every window",
        )
        gap = (merged["fwd_pct_free"] - merged["fwd_pct_paid"]).median()
        self.assertGreater(float(gap), 2.5)


class FrozenMetricTests(_BacktestCase):
    def setUp(self):
        self.expected = json.loads(
            backtest.DEFAULT_EXPECTED.read_text(encoding="utf-8")
        )
        self.tolerance = self.expected["tolerance"]

    def _pairs(self):
        for source, block in self.expected["sources"].items():
            for horizon, hblock in block["horizons"].items():
                live_hblock = _Harness.summary["sources"][source]["horizons"][horizon]
                for section in ("gated", "ungated"):
                    for label, frozen in (hblock.get(section) or {}).items():
                        live = live_hblock[section][label]
                        yield source, horizon, section, label, frozen, live

    def test_fixture_hash_matches_the_frozen_run(self):
        live = backtest.fixture_sha256(backtest.DEFAULT_FIXTURE)
        self.assertEqual(
            live,
            self.expected["fixture_sha256"],
            "fixture changed without a refreeze: run "
            "python -m app.backtest --write-expected --write-doc",
        )

    def test_tail_claim_holds_within_tolerance(self):
        for source, horizon, section, label, frozen, live in self._pairs():
            with self.subTest(source=source, horizon=horizon, section=section, label=label):
                self.assertEqual(frozen["days"], live["days"])
                self.assertAlmostEqual(
                    frozen["tail_loss_rate"],
                    live["tail_loss_rate"],
                    delta=self.tolerance["tail_loss_rate_pp"],
                    msg="tail rate moved past tolerance",
                )

    def test_edge_matches_the_documented_run(self):
        for source, horizon, section, label, frozen, live in self._pairs():
            with self.subTest(source=source, horizon=horizon, section=section, label=label):
                self.assertAlmostEqual(
                    frozen["mean"],
                    live["mean"],
                    delta=self.tolerance["mean_pct"],
                    msg="edge moved past tolerance: retune, or update "
                    "docs/signal-research.md and refreeze in the same PR",
                )


class ReportTests(_BacktestCase):
    @unittest.skipUnless(
        backtest.DEFAULT_DOC.exists(),
        "the built image mounts tests/ but not docs/; run this locally",
    )
    def test_committed_report_matches_the_harness(self):
        committed = backtest.DEFAULT_DOC.read_text(encoding="utf-8").replace(
            "\r\n", "\n"
        )
        self.assertEqual(
            committed,
            backtest.render_report(_Harness.summary),
            "docs/signal-validation-report.md is stale: run "
            "python -m app.backtest --write-doc",
        )


if __name__ == "__main__":
    unittest.main()
