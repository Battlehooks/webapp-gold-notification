"""Storage for price history: SQLite, or Postgres when DATABASE_URL is set
(this service's own schema, see app/pg_compat.py). This service owns the
`prices` table exclusively -- no other service reads it directly, only via
HTTP."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from app.config import DATABASE_URL, DB_PATH, DB_SCHEMA

WATCHLIST_SCHEMA = """
CREATE TABLE IF NOT EXISTS watchlist_observations (
    asset_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    price_type TEXT NOT NULL,
    session_date TEXT NOT NULL,
    value DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (asset_id, provider, price_type, session_date)
);
CREATE TABLE IF NOT EXISTS watchlist_quotes (
    asset_id TEXT NOT NULL,
    sampled_at TEXT NOT NULL,
    last DOUBLE PRECISION NOT NULL,
    bid DOUBLE PRECISION NOT NULL,
    ask DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (asset_id, sampled_at)
);
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS prices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    sell REAL NOT NULL,
    buyback REAL NOT NULL,
    source_updated_at TEXT,
    fetched_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_prices_source_time ON prices (source, fetched_at);
CREATE TABLE IF NOT EXISTS signal_history (
    source TEXT NOT NULL,
    as_of TEXT NOT NULL,
    signal TEXT NOT NULL,
    close REAL NOT NULL,
    reasons TEXT NOT NULL,
    features TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (source, as_of)
);
""" + WATCHLIST_SCHEMA


PG_SCHEMA = """
CREATE TABLE IF NOT EXISTS prices (
    id BIGSERIAL PRIMARY KEY,
    source TEXT NOT NULL,
    sell DOUBLE PRECISION NOT NULL,
    buyback DOUBLE PRECISION NOT NULL,
    source_updated_at TEXT,
    fetched_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_prices_source_time ON prices (source, fetched_at);
CREATE TABLE IF NOT EXISTS signal_history (
    source TEXT NOT NULL,
    as_of TEXT NOT NULL,
    signal TEXT NOT NULL,
    close DOUBLE PRECISION NOT NULL,
    reasons TEXT NOT NULL,
    features TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (source, as_of)
);
""" + WATCHLIST_SCHEMA


def connect(*, initialize: bool = True) -> sqlite3.Connection:
    if DATABASE_URL:
        from app import pg_compat

        return pg_compat.connect(
            DATABASE_URL, DB_SCHEMA, PG_SCHEMA if initialize else None, id_tables={"prices"}
        )
    if not initialize:
        conn = sqlite3.connect(DB_PATH.resolve().as_uri() + "?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        return conn
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def insert_price(conn: sqlite3.Connection, price: dict) -> None:
    conn.execute(
        "INSERT INTO prices (source, sell, buyback, source_updated_at, fetched_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            price["source"],
            price["sell"],
            price["buyback"],
            price.get("source_updated_at"),
            datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        ),
    )
    conn.commit()


def insert_price_at(conn: sqlite3.Connection, price: dict, fetched_at: str) -> None:
    conn.execute(
        "INSERT INTO prices (source, sell, buyback, source_updated_at, fetched_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            price["source"],
            price["sell"],
            price["buyback"],
            price.get("source_updated_at"),
            fetched_at,
        ),
    )
    conn.commit()


def price_days_present(conn: sqlite3.Connection, source: str) -> set[str]:
    rows = conn.execute(
        "SELECT DISTINCT substr(fetched_at, 1, 10) AS d FROM prices WHERE source = ?",
        (source,),
    ).fetchall()
    return {row["d"] for row in rows}


def previous_price(conn: sqlite3.Connection, source: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM prices WHERE source = ? ORDER BY id DESC LIMIT 1",
        (source,),
    ).fetchone()


def price_before(conn: sqlite3.Connection, source: str, minutes_ago: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM prices WHERE source = ? AND fetched_at <= datetime('now', ?) "
        "ORDER BY fetched_at DESC LIMIT 1",
        (source, f"-{int(minutes_ago)} minutes"),
    ).fetchone()


def recent_prices(conn: sqlite3.Connection, source: str, days: int = 30) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM prices WHERE source = ? AND fetched_at >= datetime('now', ?) "
        "ORDER BY fetched_at",
        (source, f"-{int(days)} days"),
    ).fetchall()


def price_window(conn: sqlite3.Connection, source: str, days: int = 30) -> sqlite3.Row:
    """Row count and first/last timestamp of the window recent_prices reads."""
    return conn.execute(
        "SELECT COUNT(*) AS n, MIN(fetched_at) AS first_at, MAX(fetched_at) AS last_at "
        "FROM prices WHERE source = ? AND fetched_at >= datetime('now', ?)",
        (source, f"-{int(days)} days"),
    ).fetchone()


def last_price_per_range(
    conn: sqlite3.Connection, source: str, ranges: list[tuple[str, str]]
) -> list[sqlite3.Row]:
    """Newest row of each [lo, hi) range that has one, sorted by time. One
    statement; the id tie-break keeps the last of rows sharing a timestamp."""
    if not ranges:
        return []
    terms = []
    params: list = []
    for i, (lo, hi) in enumerate(ranges):
        terms.append(
            f"SELECT * FROM (SELECT sell, buyback, fetched_at FROM prices "
            f"WHERE source = ? AND fetched_at >= ? AND fetched_at < ? "
            f"ORDER BY fetched_at DESC, id DESC LIMIT 1) AS b{i}"
        )
        params.extend((source, lo, hi))
    rows = conn.execute(" UNION ALL ".join(terms), params).fetchall()
    return sorted(rows, key=lambda r: r["fetched_at"])


def record_signal(conn: sqlite3.Connection, row: dict) -> bool:
    """Insert one daily signal snapshot, once per source per day. Returns True
    when the row was new; a repeated call is a no-op."""
    cur = conn.execute(
        "INSERT INTO signal_history "
        "(source, as_of, signal, close, reasons, features, recorded_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (source, as_of) DO NOTHING",
        (
            row["source"],
            row["as_of"],
            row["signal"],
            row["close"],
            row["reasons"],
            row["features"],
            row["recorded_at"],
        ),
    )
    conn.commit()
    return cur.rowcount > 0


def signal_history(conn: sqlite3.Connection, source: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM signal_history WHERE source = ? ORDER BY as_of", (source,)
    ).fetchall()


def prices_since(conn: sqlite3.Connection, source: str, since: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT fetched_at, sell, buyback FROM prices WHERE source = ? AND fetched_at >= ? "
        "ORDER BY fetched_at",
        (source, since),
    ).fetchall()


def daily_closes_sql(source_count: int, cutoff: str) -> str:
    """SELECT the last row of each calendar day, for `source_count` sources from
    `cutoff` (a SQL expression with one placeholder) on. Bind with
    daily_closes_params.

    Crypto logs every minute, so grouping by day reads hundreds of thousands of
    rows for a few hundred closes. This finds each source's newest timestamp,
    then the newest one before that day, and so on: one index lookup per day.
    Rows sharing the day's last timestamp all come back, highest id last."""
    sources = " UNION ALL ".join(["SELECT CAST(? AS TEXT) AS source"] * source_count)
    return (
        f"WITH RECURSIVE closes(source, last_at) AS ("
        f"  SELECT s.source, (SELECT MAX(fetched_at) FROM prices "
        f"                    WHERE source = s.source AND fetched_at >= {cutoff}) "
        f"  FROM ({sources}) s "
        f"  UNION ALL "
        # 'YYYY-MM-DD' sorts before every timestamp of that day.
        f"  SELECT c.source, (SELECT MAX(fetched_at) FROM prices "
        f"                    WHERE source = c.source AND fetched_at >= {cutoff} "
        f"                    AND fetched_at < substr(c.last_at, 1, 10)) "
        f"  FROM closes c WHERE c.last_at IS NOT NULL"
        f") "
        f"SELECT p.source, p.sell, p.buyback, p.fetched_at "
        f"FROM closes c JOIN prices p ON p.source = c.source AND p.fetched_at = c.last_at "
        f"ORDER BY p.fetched_at, p.id"
    )


def daily_closes_params(sources: list[str], cutoff: str) -> tuple:
    return (cutoff, *sources, cutoff)


def daily_prices_since(conn: sqlite3.Connection, source: str, since: str) -> list[sqlite3.Row]:
    """The last row of each calendar day from prices_since."""
    return conn.execute(
        daily_closes_sql(1, "?"), daily_closes_params([source], since)
    ).fetchall()
