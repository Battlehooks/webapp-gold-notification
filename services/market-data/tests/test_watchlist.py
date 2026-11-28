from __future__ import annotations

import os
import tempfile
import unittest
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import requests

from app import db, main, watchlist, yahoo
from app.watchlist_import import INDODAX_PAIRS, Series, import_series, import_window, refresh_api_series, refresh_indodax_quotes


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


class FakeResponse:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


def chart_payload(stamps, closes):
    return {
        "chart": {
            "error": None,
            "result": [{"timestamp": stamps, "indicators": {"quote": [{"close": closes}]}}],
        }
    }


def epoch(*parts):
    return int(datetime(*parts, tzinfo=timezone.utc).timestamp())


def fake_chart_get(charts):
    """Serve canned chart payloads keyed by (symbol, interval, range); anything else is a 404."""

    def get(url, params=None, headers=None, timeout=None):
        key = (url.rsplit("/", 1)[-1], params["interval"], params["range"])
        if key in charts:
            return FakeResponse(200, charts[key])
        return FakeResponse(404)

    return get


class YahooTests(unittest.TestCase):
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
            self.addCleanup(WatchlistStorageTests.drop_test_schema, database_url, schema)
        sleep = patch("app.yahoo.time.sleep")
        sleep.start()
        self.addCleanup(sleep.stop)

    def test_chart_retries_connection_reset_then_succeeds(self):
        payload = chart_payload([epoch(2026, 11, 23, 14, 30)], [200.0])
        with patch("app.yahoo.requests.get") as get, patch("app.yahoo.time.sleep") as sleep:
            get.side_effect = [requests.ConnectionError("reset"), FakeResponse(200, payload)]
            result = yahoo.chart("AAPL", "1d", "1y")
        self.assertEqual(result["timestamp"], [epoch(2026, 11, 23, 14, 30)])
        self.assertEqual(get.call_count, 2)
        sleep.assert_called_once_with(2)

    def test_chart_404_raises_without_retry(self):
        with patch("app.yahoo.requests.get", return_value=FakeResponse(404)) as get, patch(
            "app.yahoo.time.sleep"
        ) as sleep:
            with self.assertRaises(ValueError):
                yahoo.chart("NOPE", "1d", "1y")
        self.assertEqual(get.call_count, 1)
        sleep.assert_not_called()

    def test_daily_series_converts_usd_with_fx_and_uses_new_york_dates(self):
        charts = {
            ("AAPL", "1d", "1y"): chart_payload(
                [epoch(2026, 10, 30, 14, 30), epoch(2026, 11, 23, 14, 30), epoch(2026, 11, 25, 2, 0)],
                [190.0, 200.0, 210.0],
            ),
            # Hourly bars: each session converts at the last rate of its own New York day.
            ("USDIDR=X", "1h", "730d"): chart_payload(
                [epoch(2026, 11, 23, 20, 0), epoch(2026, 11, 24, 4, 0),
                 epoch(2026, 11, 24, 12, 0), epoch(2026, 11, 24, 23, 0)],
                [16000.0, 16200.0, 16400.0, 16500.0],
            ),
        }
        with patch("app.yahoo.requests.get", side_effect=fake_chart_get(charts)):
            series, rows = yahoo.daily_series(
                watchlist.ASSETS["us-aapl"], date(2026, 11, 1), date(2026, 11, 28)
            )
        self.assertEqual((series.provider, series.price_type), ("Yahoo Finance", "close"))
        self.assertEqual([day for day, _ in rows], ["2026-11-23", "2026-11-24"])
        self.assertAlmostEqual(rows[0][1], 200.0 * 16200.0)
        self.assertAlmostEqual(rows[1][1], 210.0 * 16500.0)

    def test_daily_series_keeps_idr_native_prices_unconverted(self):
        charts = {
            ("BBCA.JK", "1d", "1y"): chart_payload([epoch(2026, 11, 23, 2, 0)], [4500.0]),
        }
        with patch("app.yahoo.requests.get", side_effect=fake_chart_get(charts)) as get:
            _, rows = yahoo.daily_series(
                watchlist.ASSETS["idx-bbca"], date(2026, 11, 1), date(2026, 11, 28)
            )
        self.assertEqual(rows, [("2026-11-23", 4500.0)])
        requested = [call.args[0].rsplit("/", 1)[-1] for call in get.call_args_list]
        self.assertNotIn("USDIDR=X", requested)

    def test_minute_quotes_are_converted_stored_once_and_survive_one_failure(self):
        now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        def stamp(minutes):
            return int((now - timedelta(minutes=minutes)).timestamp())

        charts = {
            ("USDIDR=X", "1m", "5d"): chart_payload([stamp(30)], [16000.0]),
            ("AAPL", "1m", "1d"): chart_payload(
                [stamp(240), stamp(10), stamp(5)], [199.0, 200.0, 201.0]
            ),
            ("TLKM.JK", "1m", "1d"): chart_payload([], []),
            ("BBRI.JK", "1m", "1d"): chart_payload([stamp(5)], [4500.0]),
        }
        # BBCA is absent from charts, so its call fails and must not stop the other assets.
        with (
            patch.dict(os.environ, {"WATCHLIST_START_DATE": ""}),
            patch("app.yahoo.requests.get", side_effect=fake_chart_get(charts)),
            self.assertLogs("app.yahoo", level="WARNING"),
        ):
            yahoo.refresh_yahoo_quotes()
            yahoo.refresh_yahoo_quotes()

        aapl = watchlist.history("us-aapl", 5)["intraday"]
        self.assertEqual(len(aapl), 2)
        self.assertEqual(
            aapl[0],
            {
                "sampled_at": (now - timedelta(minutes=10)).isoformat(timespec="seconds"),
                "last": 200.0 * 16000.0,
                "bid": 200.0 * 16000.0,
                "ask": 200.0 * 16000.0,
            },
        )
        bbri = watchlist.history("idx-bbri", 5)["intraday"]
        self.assertEqual([(row["last"], row["bid"], row["ask"]) for row in bbri], [(4500.0, 4500.0, 4500.0)])
        self.assertEqual(watchlist.history("idx-bbca", 5)["intraday"], [])

    def test_history_and_listing_report_quote_provider(self):
        self.assertEqual(watchlist.history("idx-bbca", 5)["quote_provider"], "Yahoo Finance")
        self.assertEqual(watchlist.history("crypto-usdc", 5)["quote_provider"], "Indodax")
        assets = {asset["id"]: asset for asset in watchlist.listing()["assets"]}
        self.assertEqual(assets["us-aapl"]["quote_provider"], "Yahoo Finance")
        self.assertEqual(assets["crypto-xaut"]["quote_provider"], "Indodax")
        self.assertEqual(assets["us-aapl"]["currency"], "IDR")

    def test_indodax_quote_ids_match_indodax_pairs(self):
        self.assertEqual(watchlist.INDODAX_QUOTE_IDS, set(INDODAX_PAIRS))
