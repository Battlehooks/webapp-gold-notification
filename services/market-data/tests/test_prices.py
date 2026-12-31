"""Response bodies for the price, signal, evidence, decomposition and simulate
endpoints must match what the old code produced, byte for byte.

The old /prices path (recent_prices + _downsample) is written out here as the
reference. Data sits 8 to 20 days back: well inside the 30-day window, and far
from its edge.
"""
import math
import random
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from app import db, evidence, main, signals, simulation

FMT = "%Y-%m-%d %H:%M:%S"
MAX_POINTS = [None, 2, 3, 7, 59, 60, 61, 100, 400, 401]
ANCHOR = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=20)


def at(seconds: int) -> str:
    return (ANCHOR + timedelta(seconds=seconds)).strftime(FMT)


def day_ago(days: int, hour: int) -> str:
    today = datetime.now(timezone.utc).date()
    return f"{(today - timedelta(days=days)).isoformat()} {hour:02d}:00:00"


def old_prices_body(conn, source: str, days: int, max_points) -> bytes:
    """The /prices response as the code before this change built it."""
    rows = db.recent_prices(conn, source, days=days)
    if max_points:
        rows = main._downsample(rows, max_points)
    payload = {
        "source": source,
        "points": [
            {"sell": r["sell"], "buyback": r["buyback"], "fetched_at": r["fetched_at"]}
            for r in rows
        ],
    }
    return JSONResponse(jsonable_encoder(payload)).body


def seed(rows) -> None:
    conn = db.connect()
    try:
        conn.executemany(
            "INSERT INTO prices (source, sell, buyback, source_updated_at, fetched_at) "
            "VALUES (?, ?, ?, ?, ?)",
            [(source, sell, sell, None, at_) for source, sell, at_ in rows],
        )
        conn.commit()
    finally:
        conn.close()


def datasets() -> dict:
    """Name -> (source, rows). Each source appears in SOURCE_META."""
    rng = random.Random(20261231)
    minute = [("btc", 100 + (i * 7 % 23) + i / 1000, at(i * 60)) for i in range(2 * 1440)]

    gaps, t = [], 0
    for _ in range(60):
        t += rng.choice([600, 3600, 6 * 3600, 12 * 3600])
        gaps.append(("eth", 50 + rng.random() * 10, at(t)))

    duplicates = []
    for m in range(300):
        for k in range(3):  # same timestamp, three prices; the last one written wins
            duplicates.append(("usdt", 15000 + m + k * 0.5, at(m * 60)))

    repeated = [("indogold", 1000 + k, at(3600)) for k in range(50)]
    few = [("pegadaian", 900 + k * 3, at(k * 1000)) for k in range(5)]
    irregular = [
        ("sol", 100 + rng.random() * 50, at(rng.randrange(0, 2 * 86400)))
        for _ in range(3000)
    ]
    return {
        "minute": ("btc", minute),
        "gaps": ("eth", gaps),
        "duplicates": ("usdt", duplicates),
        "repeated": ("indogold", repeated),
        "few": ("pegadaian", few),
        "irregular": ("sol", irregular),
    }


class DbCase(unittest.TestCase):
    """Points the service at a temp SQLite file and starts with an empty cache."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for patcher in (
            mock.patch.object(db, "DB_PATH", Path(tmp.name) / "market.db"),
            mock.patch.object(db, "DATABASE_URL", ""),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        main._cache.clear()


class PriceParityTests(DbCase):
    def test_prices_bodies_match_the_old_code(self):
        for name, (source, rows) in datasets().items():
            seed(rows)
            conn = db.connect()
            self.addCleanup(conn.close)
            for max_points in MAX_POINTS:
                with self.subTest(dataset=name, max_points=max_points):
                    main._cache.clear()
                    expected = old_prices_body(conn, source, 30, max_points)
                    self.assertEqual(main.prices(source, 30, max_points).body, expected)

    def test_sql_path_is_used_only_where_it_applies(self):
        for name, (source, rows) in datasets().items():
            seed(rows)
            n = len(rows)
            for max_points in MAX_POINTS:
                with self.subTest(dataset=name, max_points=max_points):
                    main._cache.clear()
                    with mock.patch.object(
                        db, "last_price_per_range", wraps=db.last_price_per_range
                    ) as spy:
                        main.prices(source, 30, max_points)
                    expected = bool(max_points) and max_points <= 400 and n > max_points
                    self.assertEqual(spy.called, expected)


class BucketRangeTests(unittest.TestCase):
    def test_ranges_keep_the_same_last_row_as_downsample(self):
        start = datetime(2026, 12, 31, 23, 59, 30)
        rng = random.Random(3)
        spans = list(range(2, 130)) + [rng.randrange(130, 4000) for _ in range(40)]
        for span in spans:
            rows = [
                {"fetched_at": (start + timedelta(seconds=s)).strftime(FMT), "sell": 0.0, "buyback": 0.0}
                for s in range(span + 1)
            ]
            for max_points in (2, 3, 7, 59, 60, 61, 100, 400):
                if max_points >= len(rows):
                    continue
                with self.subTest(span=span, max_points=max_points):
                    kept = [r["fetched_at"] for r in main._downsample(rows, max_points)]
                    ranges = main._bucket_ranges(rows[0]["fetched_at"], rows[-1]["fetched_at"], max_points)
                    # Adjacent and covering the whole window.
                    self.assertEqual(ranges[0][0], rows[0]["fetched_at"])
                    self.assertEqual(ranges[-1][1], (start + timedelta(seconds=span + 1)).strftime(FMT))
                    for (_, hi), (lo, _) in zip(ranges, ranges[1:]):
                        self.assertEqual(hi, lo)
                    # The last second of each range is the row the old code kept.
                    expected = []
                    for lo, hi in ranges:
                        last = datetime.strptime(hi, FMT) - timedelta(seconds=1)
                        last = min(last, start + timedelta(seconds=span))
                        expected.append(last.strftime(FMT))
                    self.assertEqual(kept, expected)


class DailyRowParityTests(DbCase):
    """Endpoints that now read one row per day must match the every-row reads."""

    def seed_intraday(self) -> None:
        rng = random.Random(7)
        rows = []
        for source, base in (("btc", 1000.0), ("usdt", 15000.0), ("pegadaian", 900.0)):
            for k in range(50, 0, -1):
                if k % 11 == 0:  # a day with no data
                    continue
                for hour in (0, 9, 17, 23):
                    rows.append((source, base * rng.uniform(0.9, 1.1), day_ago(k, hour)))
                # Two more rows at the day's last timestamp: the last one written wins.
                for _ in range(2):
                    rows.append((source, base * rng.uniform(0.9, 1.1), day_ago(k, 23)))
        seed(rows)

    def test_evidence_matches_the_every_row_read(self):
        self.seed_intraday()
        conn = db.connect()
        self.addCleanup(conn.close)
        for k in range(45, 0, -1):
            db.record_signal(conn, {
                "source": "btc", "as_of": day_ago(k, 0)[:10], "signal": ("BUY", "WAIT", "SELL")[k % 3],
                "close": 1000.0 + k, "reasons": "[]", "features": "{}", "recorded_at": day_ago(k, 0),
            })
        new = evidence.overview(conn)
        with mock.patch.object(db, "daily_prices_since", db.prices_since):
            old = evidence.overview(conn)
        self.assertEqual(new, old)
        btc = next(s for s in new["sources"] if s["source"] == "btc")
        self.assertTrue(any(label["live"]["samples"] for label in btc["labels"]))

    def test_decomposition_and_simulate_match_the_every_row_read(self):
        self.seed_intraday()
        calls = (
            lambda: main.decomposition("pegadaian", 60),
            lambda: main.simulate_source("btc", 5, 180, 200),
        )
        for call in calls:
            main._cache.clear()
            new = call().body
            main._cache.clear()
            with mock.patch.object(signals, "load_daily_frame", signals.load_frame):
                old = call().body
            self.assertEqual(new, old)


class SignalParityTests(DbCase):
    def seed_daily(self, source: str, days_back, base: float) -> None:
        rows = []
        for k in days_back:
            wave = base + 20 * math.sin(k / 9) + 0.1 * (300 - k)
            rows.append((source, wave, day_ago(k, 12)))
            rows.append((source, wave + 0.5, day_ago(k, 18)))
        seed(rows)

    def test_signals_body_matches_direct_computation(self):
        self.seed_daily("btc", range(250, 0, -1), 100.0)
        self.seed_daily("eth", range(250, 0, -1), 50.0)
        conn = db.connect()
        self.addCleanup(conn.close)
        for days in (30, 120):
            main._cache.clear()
            window = max(days, signals.SIGNAL_TREND_HISTORY_DAYS)
            df = signals.load_daily_frame(conn, ["btc"], days=window)
            result = signals.compute_stats(df)["btc"]
            expected = {
                "source": "btc",
                **result,
                "evidence": evidence.for_source(conn, "btc", result["signal"]),
            }
            self.assertEqual(
                main.signal_for_source("btc", days).body,
                JSONResponse(jsonable_encoder(expected)).body,
            )

        main._cache.clear()
        window = signals.SIGNAL_TREND_HISTORY_DAYS
        df = signals.load_daily_frame(conn, signals.GROUPS["crypto"]["sources"], days=window)
        computed = signals.compute_stats(df)
        for name, result in computed.items():
            result["evidence"] = evidence.for_source(conn, name, result["signal"])
        expected = {"group": "crypto", "sources": computed}
        self.assertEqual(
            main.signals_for_group("crypto", 30).body,
            JSONResponse(jsonable_encoder(expected)).body,
        )

    def test_evidence_decomposition_and_simulate_match_direct_computation(self):
        self.seed_daily("pegadaian", range(55, 0, -1), 900.0)
        self.seed_daily("usdt", range(55, 0, -1), 15000.0)
        self.seed_daily("btc", range(250, 0, -1), 100.0)
        conn = db.connect()
        self.addCleanup(conn.close)

        main._cache.clear()
        expected = evidence.overview(conn)
        self.assertEqual(
            main.evidence_overview().body,
            JSONResponse(jsonable_encoder(expected)).body,
        )

        main._cache.clear()
        fx = signals.DECOMPOSITION_FX_SOURCE
        df = signals.load_frame(conn, ["pegadaian", fx], days=60)
        result = signals.compute_decomposition(
            signals.daily_closes(df, "pegadaian"), signals.daily_closes(df, fx)
        )
        expected = {"source": "pegadaian", "fx_source": fx, **result}
        self.assertEqual(
            main.decomposition("pegadaian", 60).body,
            JSONResponse(jsonable_encoder(expected)).body,
        )

        main._cache.clear()
        df = signals.load_frame(conn, ["btc"], days=365)
        expected = simulation.simulate(df, "btc", 5, 365, 200)
        self.assertEqual(
            main.simulate_source("btc", 5, 365, 200).body,
            JSONResponse(jsonable_encoder(expected)).body,
        )


if __name__ == "__main__":
    unittest.main()
