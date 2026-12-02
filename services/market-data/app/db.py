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
