"""The daily-close query must return what grouping every row by day returned,
without reading every row."""
import random
import sqlite3
import unittest
from datetime import datetime, timedelta, timezone

from app import db, signals

GROUP_BY_SQL = (
    "SELECT p.source, p.sell, p.buyback, p.fetched_at FROM prices p "
    "JOIN (SELECT source, MAX(fetched_at) AS last_at FROM prices "
    "      WHERE source IN ({}) AND fetched_at >= ? "
    "      GROUP BY source, substr(fetched_at, 1, 10)) q "
    "  ON p.source = q.source AND p.fetched_at = q.last_at "
    "ORDER BY p.fetched_at, p.id"
)


def fmt(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%d %H:%M:%S")


class DailyClosesTest(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(db.SCHEMA)
        self.now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)

    def tearDown(self):
        self.conn.close()

    def add(self, source: str, moment: datetime, sell: float) -> None:
        self.conn.execute(
            "INSERT INTO prices (source, sell, buyback, fetched_at) VALUES (?, ?, ?, ?)",
            (source, sell, sell * 0.98, fmt(moment)),
        )

    def closes(self, sources, cutoff):
        rows = self.conn.execute(
            db.daily_closes_sql(len(sources), "?"), db.daily_closes_params(sources, cutoff)
        )
        return [tuple(row) for row in rows]

    def grouped(self, sources, cutoff):
        marks = ",".join("?" for _ in sources)
        return [tuple(r) for r in self.conn.execute(GROUP_BY_SQL.format(marks), (*sources, cutoff))]

    def test_matches_grouping_every_row(self):
        rng = random.Random(7)
        for source in ("btc", "eth", "usdt"):
            for _ in range(1500):
                # Random minutes over 60 days leave gaps and shared timestamps.
                back = timedelta(minutes=rng.randrange(0, 60 * 24 * 60, 15))
                self.add(source, self.now - back, rng.uniform(1, 100))
        for days in (0, 1, 7, 30, 59, 90):
            for sources in (["btc"], ["btc", "eth"], ["eth", "usdt", "btc", "nope"]):
                cutoff = fmt(self.now - timedelta(days=days, minutes=13))
                with self.subTest(days=days, sources=sources):
                    self.assertEqual(self.closes(sources, cutoff), self.grouped(sources, cutoff))

    def test_midnight_belongs_to_the_day_it_starts(self):
        self.add("btc", datetime(2026, 3, 1, 23, 59, 59), 1)
        self.add("btc", datetime(2026, 3, 2, 0, 0, 0), 2)
        rows = self.closes(["btc"], "2026-01-01 00:00:00")
        self.assertEqual([row[1] for row in rows], [1, 2])

    def test_shared_last_timestamp_returns_every_row_highest_id_last(self):
        for sell in (5, 6, 4):
            self.add("btc", datetime(2026, 3, 1, 12), sell)
        rows = self.closes(["btc"], "2026-01-01 00:00:00")
        self.assertEqual([row[1] for row in rows], [5, 6, 4])

    def test_no_rows(self):
        self.assertEqual(self.closes(["btc"], "2026-01-01 00:00:00"), [])
        self.assertTrue(signals.load_daily_frame(self.conn, ["btc"]).empty)

    def test_frame_keeps_columns_and_ignores_repeated_sources(self):
        self.add("btc", self.now - timedelta(days=1), 5)
        frame = signals.load_daily_frame(self.conn, ["btc", "btc"], days=30)
        self.assertEqual(list(frame.columns), ["source", "sell", "buyback", "fetched_at"])
        self.assertEqual(len(frame), 1)

    def test_every_price_lookup_uses_the_index(self):
        plan = self.conn.execute(
            "EXPLAIN QUERY PLAN " + db.daily_closes_sql(2, "?"),
            db.daily_closes_params(["btc", "eth"], "2026-01-01"),
        ).fetchall()
        details = [row["detail"] for row in plan]
        self.assertFalse([d for d in details if d in ("SCAN p", "SCAN prices")], details)
        self.assertEqual(sum("idx_prices_source_time" in d for d in details), 3, details)


if __name__ == "__main__":
    unittest.main()
