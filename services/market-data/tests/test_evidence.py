"""The live record: what the site said, scored only against later prices.

These tests use an in-memory SQLite database with the real schema, so the SQL
in db.py is exercised rather than mocked.
"""
import json
import sqlite3
import unittest
from datetime import date, timedelta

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


if __name__ == "__main__":
    unittest.main()
