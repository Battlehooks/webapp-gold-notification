"""Backfill one Pluang watchlist series. Preview changes unless --apply is supplied."""
from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import date
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "market-data"))

from app import db, watchlist_import as ingestion  # noqa: E402
from app.watchlist import ASSETS, DEFAULT_DAYS, MAX_DAYS  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("asset", choices=ASSETS)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--api", choices=ingestion.API_ASSETS)
    source.add_argument("--csv", type=Path, help="Authorized file with session_date,value columns")
    parser.add_argument("--provider", help="Price source shown on charts, required with --csv")
    parser.add_argument("--price-type", help="Price basis, required with --csv")
    parser.add_argument("--sessions", type=Path, help="Optional exchange calendar with a session_date column")
    parser.add_argument("--first-session", type=date.fromisoformat, help="Known first available session (YYYY-MM-DD)")
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    if not 1 <= args.days <= MAX_DAYS:
        parser.error(f"--days must be between 1 and {MAX_DAYS}")
    if args.csv and not (args.provider and args.price_type):
        parser.error("--csv requires --provider and --price-type")
    if args.api and (args.provider or args.price_type):
        parser.error("--api determines the provider and price type")
    if args.api and args.apply and not ingestion.provider_enabled(args.api):
        parser.error(f"enable WATCHLIST_{args.api.upper()}_ENABLED=1 after verifying data rights")

    asset = ASSETS[args.asset]
    try:
        start, end = ingestion.import_window(asset, args.days)
    except ValueError:
        parser.error("WATCHLIST_START_DATE must be an ISO date (YYYY-MM-DD)")
    if args.first_session:
        start = max(start, args.first_session)
    if start > end:
        parser.error("no completed sessions in the requested window")
    try:
        calendar = None
        if args.sessions:
            calendar = {
                date.fromisoformat(row["session_date"])
                for row in ingestion.csv_rows(args.sessions, ("session_date",))
            }
        if args.api:
            series, rows = ingestion.api_series(asset, args.api, start, end)
        else:
            series = ingestion.Series(asset, args.provider.strip(), args.price_type)
            rows = [
                (row["session_date"], row["value"])
                for row in ingestion.csv_rows(args.csv, ("session_date", "value"))
            ]
        report = ingestion.import_series(series, rows, start, end, apply=args.apply, calendar=calendar)
    except (OSError, ValueError, KeyError, TypeError, csv.Error, requests.RequestException) as exc:
        parser.exit(1, f"Backfill failed: {exc}\n")
    target = "Postgres" if db.DATABASE_URL else str(db.DB_PATH)
    print(json.dumps({
        "mode": "apply" if args.apply else "dry run",
        "target": target,
        "currency": asset.currency,
        "unit": asset.unit,
        "session_timezone": asset.time_zone,
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        **report,
    }, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
