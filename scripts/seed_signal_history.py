"""One-off: backfill daily closes for the signal sources in market_data.prices,
so the 200-day trend gate has enough history on day one instead of waiting
~7 months for the live jobs to accumulate it.

    python scripts/seed_signal_history.py                     # dry run, all sources
    python scripts/seed_signal_history.py --only btc pegadaian # dry run, some sources
    python scripts/seed_signal_history.py --apply             # writes rows

Sources and their upstreams:
  btc/eth/sol/usdt  Indodax daily candles (tradingview history_v2). The live
                    jobs read the same exchange's ticker, so levels match.
  pegadaian         Pegadaian's own chart API, which serves a 360-day daily
                    series in IDR/gram (harga / unit), the same units as live.
  indogold          No public daily history endpoint; skipped.

Skips today's candle (incomplete) and any day already in the table, so
re-running is safe. Each row is stamped at 23:59:00 UTC of its day because
Close is the end-of-day value; buyback = sell = Close.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

# Works from the repo (scripts/ next to services/) and from inside the
# market-data container, where /app is the service directory and the current
# working directory (python puts the script's own /tmp on sys.path, not cwd).
SERVICE_DIR = Path(__file__).resolve().parents[1] / "services" / "market-data"
for candidate in (SERVICE_DIR, Path.cwd()):
    if (candidate / "app" / "__init__.py").exists():
        sys.path.insert(0, str(candidate))
        break

from app import db  # noqa: E402
from app.config import DATABASE_URL, DB_PATH  # noqa: E402

INDODAX_HISTORY = "https://indodax.com/tradingview/history_v2"
INDODAX_SYMBOLS = {"btc": "BTCIDR", "eth": "ETHIDR", "sol": "SOLIDR", "usdt": "USDTIDR"}
PEGADAIAN_URL = "https://sahabat.pegadaian.co.id/gold/prices/chart"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
}

ALL_SOURCES = (*INDODAX_SYMBOLS, "pegadaian", "indogold")


def fetch_indodax(symbol: str, days: int) -> list[tuple[str, float]]:
    """[(day, close)] from Indodax daily candles."""
    now = datetime.now(timezone.utc)
    params = {
        "symbol": symbol,
        "tf": "1D",
        "from": int((now - timedelta(days=days)).timestamp()),
        "to": int(now.timestamp()),
    }
    resp = requests.get(INDODAX_HISTORY, params=params, timeout=30)
    resp.raise_for_status()
    candles = resp.json()
    if not isinstance(candles, list):
        raise ValueError(f"indodax {symbol}: unexpected payload {str(candles)[:120]}")
    out = {}
    for candle in sorted(candles, key=lambda c: c["Time"]):
        day = datetime.fromtimestamp(candle["Time"], timezone.utc).date().isoformat()
        out[day] = float(candle["Close"])
    return sorted(out.items())


def fetch_pegadaian(days: int) -> list[tuple[str, float, float]]:
    """[(day, sell, buyback)] in IDR/gram from Pegadaian's chart payload.

    The API returns the same daily series at several lengths (7/30/90/180/360
    points); the longest list wins for each of 'jual' and 'beli'.
    """
    resp = requests.get(
        PEGADAIAN_URL, params={"interval": 7, "isRequest": "true"}, headers=HEADERS, timeout=30
    )
    resp.raise_for_status()
    grafik = resp.json()["data"]["allGrafik"]

    series: dict[str, dict[str, float]] = {"jual": {}, "beli": {}}
    for entry in grafik:
        tipe = entry.get("tipe")
        if tipe not in series:
            continue
        fluktuasi = entry.get("jsonFluktuasi")
        if isinstance(fluktuasi, str):
            fluktuasi = json.loads(fluktuasi)
        points = (fluktuasi or {}).get("priceList") or []
        if len(points) <= len(series[tipe]):
            continue
        series[tipe] = {
            str(p["lastUpdate"])[:10]: float(p["harga"]) / float(p.get("unit") or 0.01)
            for p in points
            if p.get("harga") is not None
        }

    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).date().isoformat()
    days_with_both = sorted(set(series["jual"]) & set(series["beli"]))
    return [(d, series["jual"][d], series["beli"][d]) for d in days_with_both if d >= cutoff]


def rows_for_source(source: str, days: int) -> list[tuple[str, float, float]]:
    if source in INDODAX_SYMBOLS:
        return [(d, close, close) for d, close in fetch_indodax(INDODAX_SYMBOLS[source], days)]
    if source == "pegadaian":
        return fetch_pegadaian(days)
    raise ValueError(f"no backfill source for {source!r}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", nargs="+", choices=ALL_SOURCES, help="subset of sources")
    parser.add_argument("--days", type=int, default=400, help="how far back to fetch (default 400)")
    parser.add_argument("--apply", action="store_true", help="write rows (default is a dry run)")
    parser.add_argument(
        "--refresh-live",
        action="store_true",
        help="after writing, insert one current price per source (previous_price orders by id, "
        "so this keeps /latest pointing at today instead of the newest backfilled row)",
    )
    args = parser.parse_args()

    sources = args.only or list(ALL_SOURCES)
    target = "Postgres (DATABASE_URL set)" if DATABASE_URL else f"SQLite file {DB_PATH}"
    print(f"Target: {target}")
    print(f"Mode:   {'APPLY (writing)' if args.apply else 'DRY RUN (nothing written)'}")
    print(f"Window: last {args.days} days, today skipped\n")

    today = datetime.now(timezone.utc).date().isoformat()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=args.days)).date().isoformat()
    conn = db.connect()
    total_written = 0
    try:
        for source in sources:
            if source == "indogold":
                print(f"{source:10} skipped: no public daily history endpoint")
                continue
            try:
                rows = rows_for_source(source, args.days)
            except (OSError, ValueError, KeyError, TypeError, requests.RequestException) as exc:
                print(f"{source:10} FAILED: {type(exc).__name__}: {exc}")
                continue
            rows = [r for r in rows if cutoff <= r[0] < today]
            present = db.price_days_present(conn, source)
            missing = [r for r in rows if r[0] not in present]
            if args.apply:
                for day, sell, buyback in missing:
                    db.insert_price_at(
                        conn,
                        {
                            "source": source,
                            "sell": sell,
                            "buyback": buyback,
                            "source_updated_at": day,
                        },
                        f"{day} 23:59:00",
                    )
            total_written += len(missing)
            span = f"{rows[0][0]}..{rows[-1][0]}" if rows else "no rows"
            verb = "inserted" if args.apply else "would insert"
            print(
                f"{source:10} fetched={len(rows):5} ({span})  "
                f"already={len(rows) - len(missing):5}  {verb}={len(missing):5}"
            )
    finally:
        conn.close()

    print(f"\nRows {'inserted' if args.apply else 'to insert'}: {total_written}")
    if args.apply and args.refresh_live:
        from app import fetchers_crypto, fetchers_gold

        live = {**fetchers_crypto.FETCHERS, "pegadaian": fetchers_gold.fetch_pegadaian}
        conn = db.connect()
        try:
            for source in sources:
                fetch = live.get(source)
                if fetch is None:
                    continue
                try:
                    db.insert_price(conn, fetch())
                    print(f"live  {source:10} refreshed")
                except Exception as exc:  # noqa: BLE001 - report and continue
                    print(f"live  {source:10} FAILED: {type(exc).__name__}: {exc}")
        finally:
            conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
