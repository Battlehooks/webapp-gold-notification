"""Import complete daily observations without touching alert quotes."""
from __future__ import annotations

import csv
import logging
import math
import os
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

import requests

from app import db
from app.watchlist import ASSETS, Asset, completed_window

log = logging.getLogger(__name__)
INDODAX_PAIRS = {
    "crypto-usdc": "USDCIDR",
    "crypto-xrp": "XRPIDR",
    "crypto-paxg": "PAXGIDR",
    "crypto-xaut": "XAUTIDR",
}
API_ASSETS = {
    "indodax": tuple(INDODAX_PAIRS),
    "coingecko": ("crypto-euri",),
}
# Indodax returns a year in one request. The signal needs over 200 closes before
# its long-term check works, so every refresh fills in whatever is missing.
REFRESH_DAYS = {"indodax": 365, "coingecko": 7}


@dataclass(frozen=True)
class Series:
    asset: Asset
    provider: str
    price_type: str

    @property
    def key(self) -> tuple[str, str, str]:
        return self.asset.id, self.provider, self.price_type


def provider_enabled(provider: str) -> bool:
    return os.environ.get(f"WATCHLIST_{provider.upper()}_ENABLED") == "1"


def import_window(asset: Asset, days: int) -> tuple[date, date]:
    start, end = completed_window(asset, days)
    first_session = os.environ.get("WATCHLIST_START_DATE")
    if first_session:
        start = max(start, date.fromisoformat(first_session))
    return start, end


def csv_rows(path: Path, columns: tuple[str, ...]) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file, strict=True)
        if reader.fieldnames != list(columns):
            raise ValueError(f"{path}: expected columns {', '.join(columns)}")
        rows = list(reader)
        if any(None in row or any(value is None for value in row.values()) for row in rows):
            raise ValueError(f"{path}: wrong number of columns")
        return rows


def api_series(asset: Asset, provider: str, start: date, end: date) -> tuple[Series, list]:
    if asset.id not in API_ASSETS[provider]:
        raise ValueError(f"{provider} has no mapping for {asset.id}")
    if provider == "indodax":
        def midnight(day: date) -> int:
            return int(datetime.combine(day, time.min, timezone.utc).timestamp())

        response = requests.get(
            "https://indodax.com/tradingview/history_v2",
            params={
                "symbol": INDODAX_PAIRS[asset.id],
                "tf": "1D",
                "from": midnight(start),
                "to": midnight(end + timedelta(days=1)) - 1,
            },
            timeout=20,
        )
        response.raise_for_status()
        candles = response.json()
        if not isinstance(candles, list):
            raise ValueError("Unexpected Indodax candle response")
        dates = [datetime.fromtimestamp(int(candle["Time"]), timezone.utc) for candle in candles]
        if any(value.time() != time.min for value in dates):
            raise ValueError("Expected Indodax daily candles starting at 00:00 UTC")
        return Series(asset, "Indodax", "close"), [
            (stamp.date().isoformat(), candle["Close"]) for stamp, candle in zip(dates, candles)
        ]

    api_key = os.environ.get("WATCHLIST_COINGECKO_DEMO_KEY")
    if not api_key:
        raise ValueError("WATCHLIST_COINGECKO_DEMO_KEY is required")
    response = requests.get(
        "https://api.coingecko.com/api/v3/coins/eurite/market_chart",
        params={"vs_currency": "idr", "days": (end - start).days + 1, "interval": "daily"},
        headers={"x-cg-demo-api-key": api_key},
        timeout=20,
    )
    response.raise_for_status()
    points = []
    for timestamp, value in response.json()["prices"]:
        stamp = datetime.fromtimestamp(timestamp / 1000, timezone.utc)
        if stamp.time() == time.min:
            points.append((stamp.date().isoformat(), value))
    return Series(asset, "CoinGecko", "indicative"), points


def import_series(
    series: Series,
    rows,
    start: date,
    end: date,
    *,
    apply: bool,
    calendar: set[date] | None = None,
) -> dict:
    if not series.provider.strip() or series.price_type not in series.asset.price_types:
        raise ValueError(f"Invalid provider or price type for {series.asset.id}")

    points = {}
    skipped = 0
    every_day = series.asset.category in {"crypto", "digital-gold"}
    for day, value in rows:
        session = date.fromisoformat(day)
        price = float(value)
        if not math.isfinite(price) or price <= 0:
            raise ValueError(f"{day}: expected a positive, finite price")
        if not start <= session <= end:
            skipped += 1
            continue
        is_session = session in calendar if calendar is not None else every_day or session.weekday() < 5
        if not is_session:
            raise ValueError(f"{day}: date is outside the trading calendar")
        canonical_day = session.isoformat()
        if canonical_day in points and points[canonical_day] != price:
            raise ValueError(f"{day}: conflicting values for the same session")
        points[canonical_day] = price

    existing = {}
    # A dry run against a fresh SQLite deployment must not create its database.
    if apply or db.DATABASE_URL or db.DB_PATH.is_file():
        conn = db.connect(initialize=apply)
        try:
            if apply:
                conn.execute("BEGIN" if db.DATABASE_URL else "BEGIN IMMEDIATE")
            metadata_query = (
                "SELECT to_regclass('watchlist_observations')"
                if db.DATABASE_URL else
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'watchlist_observations'"
            )
            table = conn.execute(metadata_query).fetchone()
            if table and table[0]:
                existing = {
                    row["session_date"]: row["value"]
                    for row in conn.execute(
                        """SELECT session_date, value FROM watchlist_observations
                        WHERE asset_id = ? AND provider = ? AND price_type = ?
                          AND session_date BETWEEN ? AND ?""",
                        (*series.key, start.isoformat(), end.isoformat()),
                    ).fetchall()
                }
            if apply:
                for day, price in sorted(points.items()):
                    conn.execute(
                        """INSERT INTO watchlist_observations
                        (asset_id, provider, price_type, session_date, value) VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT (asset_id, provider, price_type, session_date)
                        DO UPDATE SET value = excluded.value
                        WHERE watchlist_observations.value <> excluded.value""",
                        (*series.key, day, price),
                    )
                conn.execute("COMMIT")
        except Exception:
            if apply:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    log.exception("Watchlist rollback failed")
            raise
        finally:
            conn.close()

    covered = existing.keys() | points.keys()
    expected = set()
    session = start
    while session <= end:
        is_session = session in calendar if calendar is not None else every_day or session.weekday() < 5
        if is_session:
            expected.add(session.isoformat())
        session += timedelta(days=1)
    return {
        "asset_id": series.asset.id,
        "provider": series.provider,
        "price_type": series.price_type,
        "first_date": min(covered, default=None),
        "last_date": max(covered, default=None),
        "expected_sessions": len(expected),
        "calendar": "supplied" if calendar is not None else ("daily" if every_day else "weekdays estimate"),
        "gaps": sorted(expected - covered),
        "inserts": len(points.keys() - existing.keys()),
        "corrections": sum(points[day] != existing[day] for day in points.keys() & existing.keys()),
        "unchanged": sum(points[day] == existing[day] for day in points.keys() & existing.keys()),
        "rows_outside_window": skipped,
    }


def refresh_api_series(provider: str) -> None:
    for asset_id in API_ASSETS[provider]:
        asset = ASSETS[asset_id]
        try:
            start, end = import_window(asset, REFRESH_DAYS[provider])
            if start > end:
                continue
            series, rows = api_series(asset, provider, start, end)
            report = import_series(series, rows, start, end, apply=True)
            log.info("Watchlist refresh %s", report)
        except Exception:
            log.exception("Watchlist refresh failed for %s (%s)", asset_id, provider)


def refresh_indodax_quotes() -> None:
    sampled = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    first_session = os.environ.get("WATCHLIST_START_DATE")
    if first_session and sampled.date() < date.fromisoformat(first_session):
        return

    response = requests.get("https://indodax.com/api/ticker_all", timeout=20)
    response.raise_for_status()
    tickers = response.json()["tickers"]
    quotes = []
    for asset_id, pair in INDODAX_PAIRS.items():
        ticker = tickers.get(f"{pair[:-3].lower()}_idr", {})
        try:
            prices = tuple(float(ticker[field]) for field in ("last", "buy", "sell"))
            if not all(math.isfinite(price) and price > 0 for price in prices):
                raise ValueError("nonpositive or nonfinite price")
        except (KeyError, TypeError, ValueError):
            log.warning("Indodax minute quote unavailable for %s", asset_id)
            continue
        quotes.append((asset_id, sampled.isoformat(timespec="seconds"), *prices))

    conn = db.connect()
    try:
        conn.execute("BEGIN" if db.DATABASE_URL else "BEGIN IMMEDIATE")
        for quote in quotes:
            conn.execute(
                """INSERT INTO watchlist_quotes (asset_id, sampled_at, last, bid, ask)
                VALUES (?, ?, ?, ?, ?) ON CONFLICT (asset_id, sampled_at) DO NOTHING""",
                quote,
            )
        conn.execute(
            "DELETE FROM watchlist_quotes WHERE sampled_at < ?",
            ((sampled - timedelta(days=2)).isoformat(timespec="seconds"),),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    log.info("Indodax watchlist minute quotes received for %s", ", ".join(quote[0] for quote in quotes))
