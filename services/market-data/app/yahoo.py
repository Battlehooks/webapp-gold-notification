"""Opt-in Yahoo Finance provider for the Pluang watchlist (WATCHLIST_YAHOO_ENABLED=1).

Yahoo's chart endpoint is unofficial. Its terms restrict redistribution and public
display, so confirm the rights before enabling it. Every price is stored in IDR:
USD closes are multiplied by the live USDIDR=X rate from Yahoo.
"""
from __future__ import annotations

import bisect
import logging
import math
import os
import time
from datetime import date, datetime, timedelta, timezone
from datetime import time as dt_time
from zoneinfo import ZoneInfo

import requests

from app import db
from app.watchlist import ASSETS, INTRADAY_HOURS, DEFAULT_DAYS, Asset
from app.watchlist_import import Series, import_series, import_window

log = logging.getLogger(__name__)

# asset id -> (Yahoo symbol, native currency of that symbol)
YAHOO_SYMBOLS = {
    "crypto-euri": ("EURI-USD", "USD"),
    "idx-bbca": ("BBCA.JK", "IDR"),
    "idx-bbri": ("BBRI.JK", "IDR"),
    "idx-tlkm": ("TLKM.JK", "IDR"),
    "us-aapl": ("AAPL", "USD"),
    "us-nvda": ("NVDA", "USD"),
    "us-voo": ("VOO", "USD"),
    "us-vt": ("VT", "USD"),
    "us-bndx": ("BNDX", "USD"),
}
FX_SYMBOL = "USDIDR=X"
PROVIDER = "Yahoo Finance"
STAGGER_SECONDS = 2.0

CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart"
HEADERS = {"User-Agent": "Mozilla/5.0"}
# Sleeps between the attempts: 4 attempts in total.
RETRY_SLEEPS = (2, 4, 8)


def chart(symbol: str, interval: str, range_: str) -> dict:
    """Return the first result of a Yahoo chart call. Retries transient failures."""
    url = f"{CHART_URL}/{symbol}"
    attempts = len(RETRY_SLEEPS) + 1
    for attempt in range(attempts):
        last = attempt == attempts - 1
        try:
            response = requests.get(
                url, params={"interval": interval, "range": range_}, headers=HEADERS, timeout=20
            )
        except (requests.ConnectionError, requests.Timeout):
            if last:
                raise
        else:
            status = response.status_code
            if status == 200:
                return _chart_result(symbol, response.json())
            if status != 429 and status < 500:
                raise ValueError(f"Yahoo chart {symbol} returned HTTP {status}")
            if last:
                raise ValueError(f"Yahoo chart {symbol} kept returning HTTP {status}")
        time.sleep(RETRY_SLEEPS[attempt])
    raise AssertionError("unreachable")


def _chart_result(symbol: str, payload) -> dict:
    if not isinstance(payload, dict):
        raise ValueError(f"Yahoo chart {symbol}: unexpected response")
    chart_data = payload.get("chart") or {}
    if chart_data.get("error"):
        raise ValueError(f"Yahoo chart {symbol}: {chart_data['error']}")
    results = chart_data.get("result")
    if not results:
        raise ValueError(f"Yahoo chart {symbol}: no result")
    return results[0]


def bars(result: dict) -> list[tuple[int, float]]:
    """(epoch seconds, close) pairs, skipping missing and non-positive closes."""
    timestamps = result.get("timestamp") or []
    quote = ((result.get("indicators") or {}).get("quote") or [{}])[0] or {}
    closes = quote.get("close") or []
    out = []
    for stamp, close in zip(timestamps, closes):
        if close is None:
            continue
        value = float(close)
        if not math.isfinite(value) or value <= 0:
            continue
        out.append((int(stamp), value))
    return out


def rate_at(fx_bars: list[tuple[int, float]]):
    """Return lookup(ts): the USDIDR rate of the latest bar at or before ts."""
    if not fx_bars:
        raise ValueError("no USDIDR rate")
    ordered = sorted(fx_bars)
    stamps = [stamp for stamp, _ in ordered]
    rates = [rate for _, rate in ordered]

    def lookup(ts: int) -> float:
        index = bisect.bisect_right(stamps, ts) - 1
        return rates[max(index, 0)]

    return lookup


def _fx_daily(fx_cache: dict | None) -> list[tuple[int, float]]:
    if fx_cache is not None and "bars" in fx_cache:
        return fx_cache["bars"]
    time.sleep(STAGGER_SECONDS)
    # Yahoo's own daily USDIDR bars carry bad closes (17,708 against ~18,300 on 2026-11-27),
    # so daily conversion uses the hourly series, which stays clean.
    fx = bars(chart(FX_SYMBOL, "1h", "730d"))
    if fx_cache is not None:
        fx_cache["bars"] = fx
    return fx


def daily_series(
    asset: Asset, start: date, end: date, fx_cache: dict | None = None
) -> tuple[Series, list[tuple[str, float]]]:
    if asset.id not in YAHOO_SYMBOLS:
        raise ValueError(f"Yahoo has no mapping for {asset.id}")
    symbol, currency = YAHOO_SYMBOLS[asset.id]
    zone = ZoneInfo(asset.time_zone)
    native = bars(chart(symbol, "1d", "1y"))
    lookup = rate_at(_fx_daily(fx_cache)) if currency == "USD" else None
    rows = []
    for ts, close in native:
        session = datetime.fromtimestamp(ts, zone).date()
        if not start <= session <= end:
            continue
        # Convert at the last rate of the session's local day, the nearest hour to the close.
        day_end = datetime.combine(session + timedelta(days=1), dt_time.min, zone).timestamp() - 1
        value = close * lookup(day_end) if lookup else close
        rows.append((session.isoformat(), value))
    return Series(asset, PROVIDER, "close"), rows


def refresh_yahoo_series() -> None:
    fx_cache: dict = {}
    for index, asset_id in enumerate(YAHOO_SYMBOLS):
        if index:
            time.sleep(STAGGER_SECONDS)
        try:
            asset = ASSETS[asset_id]
            start, end = import_window(asset, DEFAULT_DAYS)
            if start > end:
                continue
            series, rows = daily_series(asset, start, end, fx_cache)
            report = import_series(series, rows, start, end, apply=True)
            log.info("Watchlist refresh %s", report)
        except Exception:
            log.exception("Yahoo watchlist refresh failed for %s", asset_id)


def refresh_yahoo_quotes() -> None:
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    first_session = os.environ.get("WATCHLIST_START_DATE")
    if first_session and now.date() < date.fromisoformat(first_session):
        return

    fx_lookup = None
    try:
        fx_lookup = rate_at(bars(chart(FX_SYMBOL, "1m", "5d")))
    except Exception:
        log.exception("Yahoo USDIDR minute rate unavailable")

    cutoff = now.timestamp() - (INTRADAY_HOURS + 1) * 3600
    quotes = []
    for asset_id, (symbol, currency) in YAHOO_SYMBOLS.items():
        time.sleep(STAGGER_SECONDS)
        try:
            if currency == "USD" and fx_lookup is None:
                raise ValueError("no USDIDR rate")
            for stamp, close in bars(chart(symbol, "1m", "1d")):
                if stamp < cutoff:
                    continue
                value = close * fx_lookup(stamp) if currency == "USD" else close
                sampled_at = datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec="seconds")
                # Yahoo publishes no bid or ask, so the last price stands in for both.
                quotes.append((asset_id, sampled_at, value, value, value))
        except Exception:
            log.warning("Yahoo minute quote unavailable for %s", asset_id, exc_info=True)

    if not quotes:
        return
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
            ((now - timedelta(days=2)).isoformat(timespec="seconds"),),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    log.info("Yahoo watchlist minute quotes received for %s", ", ".join(sorted({q[0] for q in quotes})))
