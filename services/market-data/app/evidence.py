"""What the signal has actually done: the frozen backtest beside the live record.

The API attaches this to every signal so a label is never shown bare. The two
sources are deliberately separate:

* `historical` -- the committed backtest artifact (`app/evidence.json`), frozen
  by `python -m app.backtest --write-expected`. In-sample: the thresholds were
  chosen on this history, so it is context, not a forecast.
* `live` -- rows this service recorded from the day it was deployed, scored
  only against prices dated after the decision. Empty until 30-day windows
  close, and honest about it.

Neither number is advice. The UI shows which one it is quoting.
"""
from __future__ import annotations

import json
import math
from bisect import bisect_left
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from app import db, metrics, signals
from app.costs import COST_BPS

ARTIFACT = Path(__file__).resolve().parent / "evidence.json"
HORIZON_DAYS = 30
MAX_EXIT_LAG_DAYS = 3
# Below this the live record is a hint, not a base rate.
MIN_FORWARD_SAMPLES = 20


def load_artifact(path: Path = ARTIFACT) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"sources": {}}


def _json_safe(value):
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def record_daily_signals(conn, today: date | None = None) -> int:
    """Record one snapshot per source for the last completed day. Idempotent:
    a second call for the same day (a restart, a retry) adds nothing, and a
    day the service was down is a gap rather than a reconstruction."""
    today = today or datetime.now(timezone.utc).date()
    df = signals.load_daily_frame(conn, list(signals.SOURCE_META))
    if df.empty:
        return 0
    # Today's close is still forming; the daily snapshot is yesterday's.
    df = df[df["fetched_at"].dt.date < today]
    if df.empty:
        return 0

    stats = signals.compute_stats(df)
    recorded = 0
    for source, stats_for_source in stats.items():
        grp = df[df["source"] == source]
        if grp.empty:
            continue
        features = {
            key: value
            for key, value in stats_for_source.items()
            if key not in ("signal", "signal_reasons")
        }
        row = {
            "source": source,
            "as_of": grp["fetched_at"].dt.date.max().isoformat(),
            "signal": stats_for_source["signal"],
            "close": float(stats_for_source["latest_sell_idr"]),
            "reasons": json.dumps(stats_for_source["signal_reasons"], ensure_ascii=False),
            "features": json.dumps(_json_safe(features), sort_keys=True, ensure_ascii=False),
            "recorded_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        }
        if db.record_signal(conn, row):
            recorded += 1
    return recorded


def _daily_buybacks(conn, source: str, since: str) -> dict[str, float]:
    daily: dict[str, float] = {}
    for row in db.buybacks_since(conn, source, since):
        day = str(row["fetched_at"])[:10]
        daily[day] = float(row["buyback"])
    return daily


def _exit_day(days: list[str], target: date) -> str | None:
    index = bisect_left(days, target.isoformat())
    if index >= len(days):
        return None
    if (date.fromisoformat(days[index]) - target).days > MAX_EXIT_LAG_DAYS:
        return None
    return days[index]


def _forward(values, block: int) -> dict | None:
    described = metrics.describe(values, block)
    if described is None:
        return None
    return {
        "samples": described["days"],
        "up_rate": described["up_rate"],
        "median": described["median"],
        "tail_loss_rate": described["tail_loss_rate"],
    }


def forward_record(
    conn,
    source: str,
    signal: str | None = None,
    horizon: int = HORIZON_DAYS,
    cost_bps: float = COST_BPS,
) -> dict:
    """Score recorded signals against prices dated after the decision. The
    baseline is every day in the same window, not every signal day, so a
    persistent label cannot look good just by being common."""
    empty = {
        "since": None,
        "horizon_days": horizon,
        "samples": 0,
        "up_rate": None,
        "median": None,
        "tail_loss_rate": None,
        "baseline": None,
        "sufficient": False,
        "needed": MIN_FORWARD_SAMPLES,
    }
    rows = db.signal_history(conn, source)
    if not rows:
        return empty
    empty["since"] = rows[0]["as_of"]

    daily = _daily_buybacks(conn, source, rows[0]["as_of"])
    days = sorted(daily)
    if len(days) < 2:
        return empty

    cost = cost_bps / 10_000.0
    recorded = []
    for row in rows:
        target = date.fromisoformat(row["as_of"]) + timedelta(days=horizon)
        exit_day = _exit_day(days, target)
        if exit_day is None:
            continue
        entry = float(row["close"]) * (1.0 + cost)
        if entry <= 0:
            continue
        exit_price = daily[exit_day] * (1.0 - cost)
        recorded.append((row["signal"], (exit_price / entry - 1.0) * 100.0))

    baseline_values = []
    for day in days:
        target = date.fromisoformat(day) + timedelta(days=horizon)
        exit_day = _exit_day(days, target)
        if exit_day is None:
            continue
        entry = daily[day] * (1.0 + cost)
        exit_price = daily[exit_day] * (1.0 - cost)
        baseline_values.append((exit_price / entry - 1.0) * 100.0)

    values = [value for label, value in recorded if signal is None or label == signal]
    stats = _forward(values, horizon)
    if stats is None:
        return empty
    return {
        "since": empty["since"],
        "horizon_days": horizon,
        "samples": stats["samples"],
        "up_rate": stats["up_rate"],
        "median": stats["median"],
        "tail_loss_rate": stats["tail_loss_rate"],
        "baseline": _forward(baseline_values, horizon),
        "sufficient": stats["samples"] >= MIN_FORWARD_SAMPLES,
        "needed": MIN_FORWARD_SAMPLES,
    }


def for_source(conn, source: str, signal: str, horizon: int = HORIZON_DAYS) -> dict:
    """The evidence block the API attaches to one source's current signal."""
    artifact = load_artifact()
    block = artifact.get("sources", {}).get(source)
    historical = None
    note = None
    if not block:
        note = "No backtest for this source yet."
    else:
        stats = block.get("signals", {}).get(signal)
        if not stats:
            note = f"No {signal} days in the backtest window."
        else:
            historical = {
                "window": block["window"],
                "samples": stats["days"],
                "episodes": stats["episodes"],
                "up_rate": stats["up_rate"],
                "median": stats["median"],
                "mean": stats["mean"],
                "tail_loss_rate": stats["tail_loss_rate"],
                "baseline": block["baseline"],
                "sufficient": stats["days"] >= MIN_FORWARD_SAMPLES,
            }
    return {
        "horizon_days": horizon,
        "historical": historical,
        "historical_note": note,
        "live": forward_record(conn, source, signal, horizon),
    }
