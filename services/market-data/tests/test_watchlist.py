from __future__ import annotations

import os
import tempfile
import unittest
import uuid
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from app import db, main, watchlist
from app.watchlist_import import Series, import_series, import_window, refresh_api_series, refresh_indodax_quotes


class WatchlistStorageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        database_url = os.environ.get("WATCHLIST_TEST_DATABASE_URL", "")
        schema = f"watchlist_test_{uuid.uuid4().hex}"
        settings = patch.multiple(
            db, DB_PATH=Path(directory.name) / "test.db", DATABASE_URL=database_url, DB_SCHEMA=schema
        )
        settings.start()
        self.addCleanup(settings.stop)
        if database_url:
            self.addCleanup(self.drop_test_schema, database_url, schema)
        self.series = Series(watchlist.ASSETS["crypto-usdc"], "Indodax", "close")
        self.start, self.end = watchlist.completed_window(self.series.asset, 5)
        self.first = self.start.isoformat()
        self.last = self.end.isoformat()

    @staticmethod
    def drop_test_schema(url, schema):
        import psycopg2
        from psycopg2 import sql

        conn = psycopg2.connect(url)
        try:
            with conn, conn.cursor() as cursor:
                cursor.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))
        finally:
            conn.close()

    def ingest(self, rows, *, series=None, apply=True, **kwargs):
        return import_series(series or self.series, rows, self.start, self.end, apply=apply, **kwargs)

    def test_dry_run_before_database_initialization(self):
        report = self.ingest([(self.first, 17000)], apply=False)
        self.assertEqual(report["inserts"], 1)
        self.assertFalse(db.DB_PATH.exists())
        self.assertEqual(self.ingest([(self.first, 17000)])["inserts"], 1)

    def test_apply_rerun_and_correction_do_not_change_latest_alert_quote(self):
        conn = db.connect()
        try:
            db.insert_price(conn, {"source": "btc", "sell": 104, "buyback": 100})
        finally:
            conn.close()
        before = main.latest()
        rows = [(self.first, 17000), (self.last, 18000)]
        self.assertEqual(self.ingest(rows)["inserts"], 2)
        self.assertEqual(self.ingest(rows)["unchanged"], 2)
        corrected = self.ingest([(self.first, 17100)])
        self.assertEqual((corrected["inserts"], corrected["corrections"]), (0, 1))
        self.assertEqual(main.latest(), before)
        points = watchlist.history(self.series.asset.id, 5)["points"]
        self.assertEqual([point["value"] for point in points], [17100, 18000])

    def test_invalid_batch_preserves_existing_series(self):
        self.ingest([(self.first, 17000)])
        with self.assertRaises(ValueError):
            self.ingest([(self.first, 17100), (self.last, float("nan"))])
        self.assertEqual(watchlist.history(self.series.asset.id, 5)["points"][0]["value"], 17000)

    def test_completed_window_and_calendar_keep_real_gaps(self):
        today = self.end + timedelta(days=1)
        result = self.ingest(
            [(self.first, 10), (today.isoformat(), 99)],
            calendar={self.start, self.end},
        )
        self.assertEqual(result["gaps"], [self.last])
        self.assertEqual(result["rows_outside_window"], 1)

    def test_chart_uses_one_provider_and_catalog_reports_pending(self):
        self.ingest([(self.first, 17000), (self.last, 17200)])
        alternative = Series(self.series.asset, "Alternative", "indicative")
        self.ingest([(self.last, 17500)], series=alternative)
        catalog = {asset["id"]: asset["latest"] for asset in watchlist.listing()["assets"]}
        self.assertEqual(catalog["crypto-usdc"]["provider"], "Alternative")
        self.assertIsNone(catalog["crypto-euri"])
        result = watchlist.history(self.series.asset.id, 5)
        self.assertEqual(result["provider"], "Alternative")
        self.assertEqual(result["points"], [{"session_date": self.last, "value": 17500}])

    def test_provider_failure_keeps_saved_history(self):
        self.ingest([(self.first, 17000)])
        with (
            patch.dict(os.environ, {"WATCHLIST_START_DATE": ""}),
            patch("app.watchlist_import.api_series", side_effect=ValueError("unavailable")),
            self.assertLogs("app.watchlist_import", level="ERROR"),
        ):
            refresh_api_series("indodax")
        self.assertEqual(watchlist.history(self.series.asset.id, 5)["points"][0]["value"], 17000)

    def test_forward_only_starts_when_first_session_completes(self):
        asset = self.series.asset
        first_session = self.end + timedelta(days=1)
        with patch.dict(os.environ, {"WATCHLIST_START_DATE": first_session.isoformat()}):
            self.assertEqual(import_window(asset, 90), (first_session, self.end))
            with patch("app.watchlist_import.api_series") as fetch:
                refresh_api_series("indodax")
                fetch.assert_not_called()
            with patch("app.watchlist_import.completed_window", return_value=(self.start, first_session)):
                self.assertEqual(import_window(asset, 90), (first_session, first_session))

    def test_minute_quote_is_visible_without_daily_history(self):
        with (
            patch.dict(os.environ, {"WATCHLIST_START_DATE": ""}),
            patch("app.watchlist_import.requests.get") as get,
            self.assertLogs("app.watchlist_import", level="WARNING"),
        ):
            get.return_value.json.return_value = {
                "tickers": {"usdc_idr": {"last": "18000", "buy": "17999", "sell": "18001"}},
            }
            refresh_indodax_quotes()
        self.assertEqual(main.latest(), {"sources": {}})
        result = watchlist.history(self.series.asset.id, 5)
        self.assertEqual(result["points"], [])
        self.assertEqual(len(result["intraday"]), 1)
        self.assertEqual(result["intraday"][0]["last"], 18000)
        assets = {asset["id"]: asset for asset in watchlist.listing()["assets"]}
        self.assertEqual(assets[self.series.asset.id]["quote"]["bid"], 17999)
