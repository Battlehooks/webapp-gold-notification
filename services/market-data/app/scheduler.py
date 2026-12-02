"""Self-scheduling ingestion. Replaces the root project's host-level cron:
this service is meant to run as an always-on container, so it schedules its
own periodic fetches internally via APScheduler rather than depending on the
host to trigger it -- one less piece of external infra to wire up per
deployment target.
"""
from __future__ import annotations

import logging
import traceback
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from app import db, evidence, fetchers_crypto, fetchers_gold, watchlist_import, yahoo

log = logging.getLogger("market-data.scheduler")


def _fetch_and_store(name: str, fetch_fn) -> None:
    conn = db.connect()
    try:
        price = fetch_fn()
        db.insert_price(conn, price)
        log.info("fetched %s: sell=%s buyback=%s", name, price["sell"], price["buyback"])
    except Exception:
        log.error("fetch failed for %s", name)
        traceback.print_exc()
    finally:
        conn.close()


def _fetch_crypto_fast() -> None:
    for name, fn in fetchers_crypto.FETCHERS.items():
        _fetch_and_store(name, fn)


def _fetch_indogold() -> None:
    _fetch_and_store("indogold", fetchers_gold.fetch_indogold)


def _fetch_pegadaian() -> None:
    _fetch_and_store("pegadaian", fetchers_gold.fetch_pegadaian)


def _record_signal_history() -> None:
    conn = db.connect()
    try:
        recorded = evidence.record_daily_signals(conn)
        log.info("signal history: %d row(s) recorded", recorded)
    except Exception:
        log.error("signal history snapshot failed")
        traceback.print_exc()
    finally:
        conn.close()


def start() -> BackgroundScheduler:
    scheduler = BackgroundScheduler(timezone="UTC")
    # BTC/ETH/SOL: Indodax's public API is documented at 180 req/min, so
    # every 1 min (3 requests) is comfortably safe.
    scheduler.add_job(_fetch_crypto_fast, IntervalTrigger(minutes=1), id="crypto_fast")
    # IndoGold: the Antam retail price is scraped from its harga page, which carries
    # the page's own date. How often Antam really changes it is not documented, so
    # it is fetched once daily (09:30 WIB, a chosen time, not Antam's update time).
    scheduler.add_job(_fetch_indogold, CronTrigger(hour=2, minute=30), id="indogold")
    # Pegadaian: a slow once-daily print, no point polling more often.
    scheduler.add_job(_fetch_pegadaian, CronTrigger(hour=23, minute=30), id="pegadaian")
    # One signal snapshot per source for the last completed day. Scored later
    # against realised prices, so the asset page has a live record beside the
    # in-sample backtest. Runs shortly after startup to catch yesterday, then
    # daily once the UTC day has rolled over.
    scheduler.add_job(
        _record_signal_history, CronTrigger(hour=0, minute=10), id="signal_history",
        next_run_time=datetime.now(timezone.utc) + timedelta(seconds=90),
        max_instances=1, coalesce=True,
    )
    for provider in watchlist_import.API_ASSETS:
        if watchlist_import.provider_enabled(provider):
            scheduler.add_job(
                watchlist_import.refresh_api_series, CronTrigger(hour=1, minute=15, timezone="UTC"),
                args=[provider], id=f"watchlist_{provider}", next_run_time=datetime.now(timezone.utc),
            )
    if watchlist_import.provider_enabled("indodax"):
        scheduler.add_job(
            watchlist_import.refresh_indodax_quotes, IntervalTrigger(minutes=1), id="watchlist_indodax_quotes",
            next_run_time=datetime.now(timezone.utc),
        )
    if watchlist_import.provider_enabled("yahoo"):
        scheduler.add_job(
            yahoo.refresh_yahoo_series, CronTrigger(hour=6, minute=0, timezone="UTC"),
            id="watchlist_yahoo_daily", next_run_time=datetime.now(timezone.utc),
            max_instances=1, coalesce=True,
        )
        # Offset by a minute so the startup daily run and the first quote run never overlap.
        scheduler.add_job(
            yahoo.refresh_yahoo_quotes, IntervalTrigger(minutes=5), id="watchlist_yahoo_quotes",
            next_run_time=datetime.now(timezone.utc) + timedelta(seconds=60),
            max_instances=1, coalesce=True,
        )
    scheduler.start()
    log.info("ingestion scheduler started: crypto_fast=1min indogold=daily@02:30UTC pegadaian=daily@23:30UTC")
    return scheduler
