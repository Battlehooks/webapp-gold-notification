"""Pluang listings and daily observations for the watchlist."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd
from fastapi import APIRouter, HTTPException, Query

from app import cache, db, signals

DEFAULT_DAYS = 90
MAX_DAYS = 365
INTRADAY_HOURS = 2
# Quotes for these assets come from Indodax; every other asset's quotes come from Yahoo Finance.
INDODAX_QUOTE_IDS = frozenset({"crypto-usdc", "crypto-xrp", "crypto-paxg", "crypto-xaut"})
PLUANG = "https://pluang.com"
SPOT = f"{PLUANG}/explore/crypto/spot"
GOLD = f"{PLUANG}/explore/metals-plus/gold"
IDX = f"{PLUANG}/explore/indo-market/stocks"
US = f"{PLUANG}/en/explore/us-market"
FUNDS = f"{PLUANG}/en/explore/indo-market/funds"


@dataclass(frozen=True)
class Asset:
    id: str
    symbol: str
    name: str
    category: str
    currency: str
    unit: str
    listing_url: str

    @property
    def time_zone(self) -> str:
        if self.category == "crypto":
            return "UTC"
        if self.category in {"us-stocks", "us-etfs"}:
            return "America/New_York"
        return "Asia/Jakarta"

    @property
    def quote_provider(self) -> str:
        return "Indodax" if self.id in INDODAX_QUOTE_IDS else "Yahoo Finance"

    @property
    def price_types(self) -> tuple[str, ...]:
        if self.category == "mutual-funds":
            return ("nav",)
        if self.category == "digital-gold":
            return ("midpoint", "purchase-close")
        return ("close", "indicative") if self.category == "crypto" else ("close",)


ASSETS = {
    asset.id: asset
    for asset in (
        Asset("crypto-euri", "EURI", "Eurite", "crypto", "IDR", "token", f"{PLUANG}/en/asset/crypto/EURI/10336"),
        Asset("crypto-usdc", "USDC", "USD Coin", "crypto", "IDR", "token", SPOT),
        Asset("crypto-xrp", "XRP", "XRP", "crypto", "IDR", "token", SPOT),
        Asset("crypto-paxg", "PAXG", "PAX Gold", "crypto", "IDR", "token", GOLD),
        Asset("crypto-xaut", "XAUT", "Tether Gold", "crypto", "IDR", "token", GOLD),
        Asset("pluang-gold", "GOLD", "Pluang Digital Gold", "digital-gold", "IDR", "gram", GOLD),
        Asset("idx-bbca", "BBCA", "Bank Central Asia", "idx-stocks", "IDR", "share", IDX),
        Asset("idx-bbri", "BBRI", "Bank Rakyat Indonesia", "idx-stocks", "IDR", "share", IDX),
        Asset("idx-tlkm", "TLKM", "Telkom Indonesia", "idx-stocks", "IDR", "share", IDX),
        # US assets are stored in IDR: Yahoo USD closes are converted with the live USDIDR=X rate.
        Asset("us-aapl", "AAPL", "Apple", "us-stocks", "IDR", "share", US),
        Asset("us-nvda", "NVDA", "NVIDIA", "us-stocks", "IDR", "share", US),
        Asset("us-voo", "VOO", "Vanguard S&P 500 ETF", "us-etfs", "IDR", "share", US),
        Asset("us-vt", "VT", "Vanguard Total World Stock ETF", "us-etfs", "IDR", "share", US),
        Asset("us-bndx", "BNDX", "Vanguard Total International Bond ETF", "us-etfs", "IDR", "share", US),
        Asset("mf-bdkm", "BDKM", "Batavia Dana Kas Maxima", "mutual-funds", "IDR", "unit", FUNDS),
    )
}


def completed_window(asset: Asset, days: int, now: datetime | None = None) -> tuple[date, date]:
    zone = ZoneInfo(asset.time_zone)
    today = (now.astimezone(zone) if now else datetime.now(zone)).date()
    return today - timedelta(days=days), today - timedelta(days=1)


def latest_observations(conn) -> dict[str, dict]:
    rows = conn.execute(
        """
        SELECT asset_id, provider, price_type, session_date, value
        FROM (
            SELECT *, ROW_NUMBER() OVER (
                PARTITION BY asset_id ORDER BY session_date DESC, provider, price_type
            ) AS position
            FROM watchlist_observations
        ) AS ranked
        WHERE position = 1
        """
    ).fetchall()
    return {row["asset_id"]: dict(row) for row in rows}


def latest_quotes(conn) -> dict[str, dict]:
    rows = conn.execute(
        """
        SELECT asset_id, sampled_at, last, bid, ask
        FROM (
            SELECT *, ROW_NUMBER() OVER (PARTITION BY asset_id ORDER BY sampled_at DESC) AS position
            FROM watchlist_quotes
        ) AS ranked
        WHERE position = 1
        """
    ).fetchall()
    return {row["asset_id"]: dict(row) for row in rows}


# A money-market fund's NAV only climbs, so "high against its own 30 days" is
# permanently true and the rule would answer SELL every day.
NO_SIGNAL_CATEGORIES = frozenset({"mutual-funds"})


def compute_signals(conn, now: datetime | None = None) -> dict[str, dict]:
    """The deployed rule, run on each asset's daily closes. As with the main
    sources, a quote newer than the last close stands in for today's close."""
    now = now or datetime.now(timezone.utc)
    start = (now - timedelta(days=signals.SIGNAL_TREND_HISTORY_DAYS)).date().isoformat()
    rows = conn.execute(
        """SELECT asset_id, provider, price_type, session_date, value
        FROM watchlist_observations WHERE session_date >= ?
        ORDER BY asset_id, session_date DESC, provider, price_type""",
        (start,),
    ).fetchall()
    quotes = latest_quotes(conn)

    # One series per asset, chosen the way the chart chooses it.
    series: dict[str, tuple[str, str]] = {}
    points = []
    for row in rows:
        asset = ASSETS.get(row["asset_id"])
        if asset is None or asset.category in NO_SIGNAL_CATEGORIES:
            continue
        key = (row["provider"], row["price_type"])
        if asset.id not in series:
            series[asset.id] = key
            quote = quotes.get(asset.id)
            if quote:
                sampled = datetime.fromisoformat(quote["sampled_at"])
                day = sampled.astimezone(ZoneInfo(asset.time_zone)).date().isoformat()
                if day > row["session_date"]:
                    points.append((asset.id, day, quote["last"]))
        if series[asset.id] == key:
            points.append((asset.id, row["session_date"], row["value"]))
    if not points:
        return {}

    frame = pd.DataFrame(points, columns=["source", "fetched_at", "sell"])
    frame["fetched_at"] = pd.to_datetime(frame["fetched_at"])
    stats = signals.compute_stats(frame.sort_values("fetched_at"))
    return {
        asset_id: {
            "signal": result["signal"],
            "reasons": result["signal_reasons"],
            "days_of_data": result["days_of_data"],
        }
        for asset_id, result in stats.items()
    }


_signal_cache = cache.ResponseCache()


def cached_signals() -> dict[str, dict]:
    def build() -> bytes:
        conn = db.connect()
        try:
            return json.dumps(compute_signals(conn)).encode()
        finally:
            conn.close()

    return json.loads(_signal_cache.get("signals", build))


router = APIRouter(prefix="/watchlist")


@router.get("/assets")
def listing():
    # Before connecting, so a request never holds two connections.
    computed = cached_signals()
    conn = db.connect()
    try:
        latest = latest_observations(conn)
        quotes = latest_quotes(conn)
        return {
            "assets": [
                {
                    **asdict(asset),
                    "latest": latest.get(asset.id),
                    "quote": quotes.get(asset.id),
                    "quote_provider": asset.quote_provider,
                    "signal": computed.get(asset.id),
                }
                for asset in ASSETS.values()
            ]
        }
    finally:
        conn.close()


@router.get("/assets/{asset_id}/history")
def history(asset_id: str, days: int = Query(DEFAULT_DAYS, ge=1, le=MAX_DAYS)):
    asset = ASSETS.get(asset_id)
    if asset is None:
        raise HTTPException(404, "Unknown watchlist asset")
    start, end = completed_window(asset, days)
    conn = db.connect()
    try:
        # Select one series for the whole chart, even when multiple providers overlap.
        latest = conn.execute(
            """SELECT provider, price_type FROM watchlist_observations
            WHERE asset_id = ? AND session_date <= ?
            ORDER BY session_date DESC, provider, price_type LIMIT 1""",
            (asset_id, end.isoformat()),
        ).fetchone()
        points = []
        if latest is not None:
            rows = conn.execute(
                """SELECT session_date, value FROM watchlist_observations
                WHERE asset_id = ? AND provider = ? AND price_type = ?
                  AND session_date BETWEEN ? AND ?
                ORDER BY session_date""",
                (asset_id, latest["provider"], latest["price_type"], start.isoformat(), end.isoformat()),
            ).fetchall()
            points = [dict(row) for row in rows]
        quote_start = datetime.now(timezone.utc) - timedelta(hours=INTRADAY_HOURS)
        quotes = conn.execute(
            """SELECT sampled_at, last, bid, ask FROM watchlist_quotes
            WHERE asset_id = ? AND sampled_at >= ? ORDER BY sampled_at""",
            (asset_id, quote_start.isoformat(timespec="seconds")),
        ).fetchall()
        return {
            "asset_id": asset_id,
            "provider": latest["provider"] if latest else None,
            "price_type": latest["price_type"] if latest else None,
            "quote_provider": asset.quote_provider,
            "points": points,
            "intraday": [dict(row) for row in quotes],
        }
    finally:
        conn.close()
