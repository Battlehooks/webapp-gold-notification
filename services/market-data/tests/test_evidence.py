"""The live record: what the site said, scored only against later prices.

These tests use an in-memory SQLite database with the real schema, so the SQL
in db.py is exercised rather than mocked.
"""
import json
import sqlite3
import unittest
from datetime import date, timedelta
from unittest import mock

from app import backtest, db, evidence


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(db.SCHEMA)
    return conn


def _price(conn, source: str, day: str, price: float) -> None:
    db.insert_price_at(
        conn,
        {"source": source, "sell": price, "buyback": price},
        f"{day} 23:59:00",
    )


def _quote(conn, source: str, day: str, sell: float, buyback: float) -> None:
    db.insert_price_at(
        conn,
        {"source": source, "sell": sell, "buyback": buyback},
        f"{day} 23:59:00",
    )


def _signal(conn, source: str, day: str, signal: str, close: float) -> bool:
    return db.record_signal(
        conn,
        {
            "source": source,
            "as_of": day,
            "signal": signal,
            "close": close,
            "reasons": "[]",
            "features": "{}",
            "recorded_at": f"{day} 00:10:00",
        },
    )


class ArtifactTests(unittest.TestCase):
    def test_committed_artifact_matches_the_frozen_report(self):
        expected = json.loads(
            backtest.DEFAULT_EXPECTED.read_text(encoding="utf-8")
        )
        artifact = json.loads(evidence.ARTIFACT.read_text(encoding="utf-8"))
        self.assertEqual(artifact, backtest.build_evidence(expected))

    def test_every_artifact_number_has_a_report_row(self):
        artifact = json.loads(evidence.ARTIFACT.read_text(encoding="utf-8"))
        expected = json.loads(
            backtest.DEFAULT_EXPECTED.read_text(encoding="utf-8")
        )
        for source, block in artifact["sources"].items():
            horizon = expected["sources"][source]["horizons"]["30"]
            for label, stats in block["signals"].items():
                with self.subTest(source=source, label=label):
                    self.assertEqual(stats["days"], horizon["gated"][label]["days"])


class RecordTests(unittest.TestCase):
    def test_recording_the_same_day_twice_adds_one_row(self):
        conn = _conn()
        try:
            yesterday = (date.today() - timedelta(days=1)).isoformat()
            for offset in (3, 2, 1):
                _price(conn, "btc", (date.today() - timedelta(days=offset)).isoformat(), 100 + offset)
            first = evidence.record_daily_signals(conn)
            second = evidence.record_daily_signals(conn)
            rows = db.signal_history(conn, "btc")
            self.assertEqual(first, 1)
            self.assertEqual(second, 0)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["as_of"], yesterday)
        finally:
            conn.close()

    def test_today_is_not_recorded_while_its_close_is_still_forming(self):
        conn = _conn()
        try:
            today = date.today().isoformat()
            _price(conn, "btc", today, 100.0)
            self.assertEqual(evidence.record_daily_signals(conn), 0)
            self.assertEqual(db.signal_history(conn, "btc"), [])
        finally:
            conn.close()


class ForwardRecordTests(unittest.TestCase):
    def test_scores_the_first_close_at_the_horizon(self):
        conn = _conn()
        try:
            _signal(conn, "btc", "2026-01-01", "BUY", 100.0)
            # The decision-day price is the stored close, never the exit.
            _price(conn, "btc", "2026-01-01", 100.0)
            _price(conn, "btc", "2026-01-02", 500.0)
            _price(conn, "btc", "2026-01-31", 110.0)
            _price(conn, "btc", "2026-02-05", 999.0)

            record = evidence.forward_record(conn, "btc", "BUY", horizon=30, cost_bps=0)
            self.assertEqual(record["samples"], 1)
            self.assertEqual(record["median"], 10.0)
            self.assertEqual(record["up_rate"], 100.0)
            self.assertFalse(record["sufficient"])
        finally:
            conn.close()

    def test_a_window_that_has_not_closed_contributes_nothing(self):
        conn = _conn()
        try:
            _signal(conn, "btc", "2026-01-01", "BUY", 100.0)
            _price(conn, "btc", "2026-01-01", 100.0)
            _price(conn, "btc", "2026-01-15", 120.0)
            record = evidence.forward_record(conn, "btc", "BUY", horizon=30, cost_bps=0)
            self.assertEqual(record["samples"], 0)
            self.assertIsNone(record["up_rate"])
            self.assertFalse(record["sufficient"])
        finally:
            conn.close()

    def test_the_gap_rule_rejects_a_late_exit(self):
        conn = _conn()
        try:
            _signal(conn, "btc", "2026-01-01", "BUY", 100.0)
            _price(conn, "btc", "2026-01-01", 100.0)
            # 10 days after the target: too stale to call a 30-day window.
            _price(conn, "btc", "2026-02-10", 150.0)
            record = evidence.forward_record(conn, "btc", "BUY", horizon=30, cost_bps=0)
            self.assertEqual(record["samples"], 0)
        finally:
            conn.close()

    def test_cost_is_charged_on_both_sides(self):
        conn = _conn()
        try:
            _signal(conn, "btc", "2026-01-01", "BUY", 100.0)
            _price(conn, "btc", "2026-01-01", 100.0)
            _price(conn, "btc", "2026-01-31", 110.0)
            free = evidence.forward_record(conn, "btc", "BUY", horizon=30, cost_bps=0)
            paid = evidence.forward_record(conn, "btc", "BUY", horizon=30, cost_bps=100)
            self.assertLess(paid["median"], free["median"])
            self.assertGreater(free["median"] - paid["median"], 1.5)
        finally:
            conn.close()


class BaselineBasisTests(unittest.TestCase):
    def test_a_label_on_every_day_matches_the_baseline_when_sell_exceeds_buyback(self):
        # Sell is 10% above buyback every day. The signal enters at sell, so a
        # label covering every scorable day must equal the all-days baseline.
        conn = _conn()
        try:
            start = date(2026, 1, 1)
            for i in range(59):
                day = (start + timedelta(days=i)).isoformat()
                _quote(conn, "btc", day, sell=100.0 + i, buyback=0.9 * (100.0 + i))
            for i in range(29):
                day = (start + timedelta(days=i)).isoformat()
                _signal(conn, "btc", day, "BUY", 100.0 + i)
            record = evidence.forward_record(conn, "btc", "BUY", horizon=30, cost_bps=0)
            base = record["baseline"]
            self.assertEqual(record["samples"], 29)
            self.assertEqual(base["samples"], 29)
            self.assertEqual(record["median"], base["median"])
            self.assertEqual(record["up_rate"], base["up_rate"])
        finally:
            conn.close()


class ForSourceTests(unittest.TestCase):
    def test_an_empty_live_record_is_reported_as_empty(self):
        conn = _conn()
        try:
            block = evidence.for_source(conn, "btc", "BUY")
            self.assertIsNotNone(block["historical"])
            self.assertEqual(block["live"]["samples"], 0)
            self.assertFalse(block["live"]["sufficient"])
            self.assertEqual(block["live"]["needed"], evidence.MIN_FORWARD_SAMPLES)
        finally:
            conn.close()

    def test_a_label_with_no_backtest_days_says_so(self):
        conn = _conn()
        try:
            block = evidence.for_source(conn, "pegadaian", "BUY")
            self.assertIsNone(block["historical"])
            self.assertIn("No BUY days", block["historical_note"])
        finally:
            conn.close()


class OverviewTests(unittest.TestCase):
    def test_every_source_lists_three_labels_in_order_with_a_live_record(self):
        conn = _conn()
        try:
            overview = evidence.overview(conn)
            self.assertEqual(
                set(overview), {"horizon_days", "cost_bps", "min_live_samples", "sources"}
            )
            self.assertEqual(overview["horizon_days"], 30)
            self.assertEqual(overview["min_live_samples"], evidence.MIN_FORWARD_SAMPLES)
            names = [s["source"] for s in overview["sources"]]
            known = [s for s in ("btc", "eth", "sol", "pegadaian") if s in names]
            self.assertEqual(names[: len(known)], known)
            self.assertTrue(names)
            for block in overview["sources"]:
                with self.subTest(source=block["source"]):
                    self.assertEqual(
                        set(block),
                        {"source", "window", "baseline", "thin", "labels"},
                    )
                    self.assertIsInstance(block["thin"], bool)
                    self.assertEqual(
                        set(block["window"]), {"from", "to", "samples"}
                    )
                    self.assertEqual(
                        [label["signal"] for label in block["labels"]],
                        ["BUY", "SELL", "WAIT"],
                    )
                    for label in block["labels"]:
                        self.assertEqual(set(label), {"signal", "historical", "live"})
                        self.assertEqual(label["live"]["samples"], 0)
                        self.assertEqual(
                            label["live"]["needed"], evidence.MIN_FORWARD_SAMPLES
                        )
                        self.assertIsNone(label["live"]["first_scorable_on"])
                        if label["historical"] is not None:
                            self.assertEqual(
                                set(label["historical"]),
                                {
                                    "samples",
                                    "episodes",
                                    "up_rate",
                                    "median",
                                    "mean",
                                    "tail_loss_rate",
                                    "edge_mean_pct",
                                    "edge_median_pct",
                                    "mean_ci",
                                    "sufficient",
                                },
                            )
                            self.assertEqual(
                                label["historical"]["sufficient"],
                                label["historical"]["samples"]
                                >= evidence.MIN_FORWARD_SAMPLES,
                            )
        finally:
            conn.close()

    def test_a_label_without_backtest_days_is_null_not_an_error(self):
        conn = _conn()
        try:
            artifact = {
                "generated_from": {"cost_bps": 40.0},
                "sources": {
                    "btc": {
                        "baseline": {"up_rate": 50.0},
                        "window": {"from": "2020-01-01", "to": "2020-02-01", "samples": 30},
                        "signals": {
                            "BUY": {"days": 25, "up_rate": 60.0},
                            "SELL": {"days": 0, "up_rate": None},
                        },
                    },
                    "zzz": {"baseline": {}, "window": {}, "signals": {}},
                },
            }
            with mock.patch.object(evidence, "load_artifact", return_value=artifact):
                overview = evidence.overview(conn)
            self.assertEqual([s["source"] for s in overview["sources"]], ["btc", "zzz"])
            self.assertEqual(overview["cost_bps"], 40.0)
            btc = overview["sources"][0]["labels"]
            self.assertEqual(btc[0]["historical"]["sufficient"], True)
            self.assertIsNone(btc[1]["historical"])
            self.assertIsNone(btc[2]["historical"])
            self.assertEqual(
                [label["signal"] for label in overview["sources"][1]["labels"]],
                ["BUY", "SELL", "WAIT"],
            )
        finally:
            conn.close()


class OverviewLiveTests(unittest.TestCase):
    def test_overview_live_matches_forward_record_and_names_the_first_scorable_day(self):
        conn = _conn()
        try:
            start = date(2026, 1, 1)
            for i in range(59):
                day = (start + timedelta(days=i)).isoformat()
                _quote(conn, "btc", day, sell=100.0 + i, buyback=0.9 * (100.0 + i))
            for i in range(29):
                _signal(conn, "btc", (start + timedelta(days=i)).isoformat(), "BUY", 100.0 + i)
            artifact = {
                "generated_from": {"cost_bps": 40.0, "horizon_days": 30},
                "sources": {
                    "btc": {
                        "baseline": {"median": 1.0},
                        "window": {"from": "2016-12-04", "to": "2026-12-01", "samples": 30},
                        "signals": {"BUY": {"days": 25, "median": 2.0, "mean_ci": [0.5, 3.5]}},
                    }
                },
            }
            with mock.patch.object(evidence, "load_artifact", return_value=artifact):
                overview = evidence.overview(conn)
            btc = overview["sources"][0]
            self.assertTrue(btc["thin"])
            buy = btc["labels"][0]
            self.assertEqual(buy["live"]["first_scorable_on"], "2026-01-31")
            self.assertEqual(buy["historical"]["edge_median_pct"], 1.0)
            self.assertEqual(buy["historical"]["mean_ci"], [0.5, 3.5])
            expected = evidence.forward_record(conn, "btc", "BUY", horizon=30, cost_bps=40.0)
            live = {k: v for k, v in buy["live"].items() if k != "first_scorable_on"}
            self.assertEqual(live, expected)
            self.assertEqual(buy["live"]["samples"], 29)
            self.assertIsNone(btc["labels"][1]["historical"])
        finally:
            conn.close()

    def _btc_live(self, conn) -> dict:
        btc = next(s for s in evidence.overview(conn)["sources"] if s["source"] == "btc")
        return {label["signal"]: label["live"] for label in btc["labels"]}

    def test_each_label_is_dated_from_its_own_first_call(self):
        conn = _conn()
        try:
            _signal(conn, "btc", "2026-01-01", "WAIT", 100.0)
            _signal(conn, "btc", "2026-01-10", "SELL", 110.0)
            _price(conn, "btc", "2026-01-01", 100.0)
            _price(conn, "btc", "2026-01-10", 110.0)
            live = self._btc_live(conn)
            self.assertEqual(live["WAIT"]["first_scorable_on"], "2026-01-31")
            self.assertEqual(live["SELL"]["first_scorable_on"], "2026-02-09")
            self.assertIsNone(live["BUY"]["first_scorable_on"])
        finally:
            conn.close()

    def test_a_single_price_day_still_dates_the_first_call(self):
        conn = _conn()
        try:
            _signal(conn, "btc", "2026-01-01", "WAIT", 100.0)
            _price(conn, "btc", "2026-01-01", 100.0)
            live = self._btc_live(conn)
            self.assertEqual(live["WAIT"]["first_scorable_on"], "2026-01-31")
            self.assertEqual(live["WAIT"]["samples"], 0)
        finally:
            conn.close()

    def test_an_abandoned_call_does_not_set_the_first_scorable_day(self):
        conn = _conn()
        try:
            # The 2026-01-01 SELL's exit day is 2026-01-31; the nearest price
            # is 2026-02-10, ten days late, so that call is dropped.
            _signal(conn, "btc", "2026-01-01", "SELL", 100.0)
            _signal(conn, "btc", "2026-02-10", "SELL", 110.0)
            _price(conn, "btc", "2026-01-01", 100.0)
            _price(conn, "btc", "2026-02-10", 110.0)
            live = self._btc_live(conn)
            self.assertEqual(live["SELL"]["first_scorable_on"], "2026-03-12")
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
