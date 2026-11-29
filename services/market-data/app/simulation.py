"""What-if simulation for one source.

Two independent answers, both percentage-based so the caller can scale them to
any amount:

* Historical replay -- every past entry date, held for `horizon_days` and
  exited on the first trading day at or after that horizon. "Buy" pays the
  sell price on entry and receives the buyback price on exit, so the real
  buy/sell spread is included; "hold" values an existing position from
  buyback to buyback. This is evidence, not a forecast.
* Forward projection -- a bootstrap of `horizon_days` daily returns drawn from
  the source's own history. Seeded so the same request always returns the same
  answer. It is a model output, and the disclaimer belongs in the UI.

The numbers are deliberately not rounded to IDR here: the user's amount is a
frontend concern, and keeping percentages lets it recompute without a fetch.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

PROJECTION_PATHS = 2000
# Below this the replay has too few windows to say anything useful.
MIN_REPLAY_SAMPLES = 5
# Below this the bootstrap has too few returns to draw from.
MIN_RETURNS = 10
# A daily series with a missing weekend or holiday can still answer a 7-day
# question; a series with a four-month hole cannot. Skip exits that overshoot
# the horizon by more than this, instead of silently reporting a long hold.
MAX_EXIT_LAG_DAYS = 3


def daily_quotes(df: pd.DataFrame, source: str) -> pd.DataFrame:
    """Per-day last sell/buyback for one source, days without a row dropped.
    Non-positive quotes are skipped so every division below is safe."""
    grp = df[df["source"] == source]
    if grp.empty:
        return pd.DataFrame(columns=["sell", "buyback"])
    daily = grp.set_index("fetched_at")[["sell", "buyback"]].resample("D").last().dropna()
    return daily[(daily > 0).all(axis=1)].sort_index()


def _stats(values: list[float] | np.ndarray) -> dict | None:
    if len(values) == 0:
        return None
    a = np.asarray(values, dtype=float)
    p10, p25, p50, p75, p90 = np.percentile(a, [10, 25, 50, 75, 90])
    return {
        "samples": int(a.size),
        "min": round(float(a.min()), 2),
        "p10": round(float(p10), 2),
        "p25": round(float(p25), 2),
        "median": round(float(p50), 2),
        "p75": round(float(p75), 2),
        "p90": round(float(p90), 2),
        "max": round(float(a.max()), 2),
        "mean": round(float(a.mean()), 2),
        # Share of windows that ended above break-even, in percent.
        "win_rate": round(float((a > 0).mean()) * 100, 1),
    }


def _replay(daily: pd.DataFrame, horizon_days: int, buy: bool) -> list[dict]:
    """Every historical entry date is its own "what if I had bought that day"
    question, so windows intentionally overlap."""
    if daily.empty:
        return []
    dates = daily.index
    sells = daily["sell"].to_numpy()
    buybacks = daily["buyback"].to_numpy()
    entry_col = sells if buy else buybacks
    windows: list[dict] = []
    for i, entry_day in enumerate(dates):
        target = entry_day + pd.DateOffset(days=horizon_days)
        j = int(dates.searchsorted(target))
        if j >= len(dates):
            break
        if (dates[j] - target).days > MAX_EXIT_LAG_DAYS:
            continue
        base = float(entry_col[i])
        exit_price = float(buybacks[j])
        if base <= 0:
            continue
        windows.append(
            {
                "entry_date": entry_day.date().isoformat(),
                "exit_date": dates[j].date().isoformat(),
                "pct": round((exit_price / base - 1) * 100, 2),
            }
        )
    return windows


def _projection(
    daily: pd.DataFrame,
    horizon_days: int,
    sell_now: float,
    buyback_now: float,
    paths: int,
) -> dict | None:
    """Bootstrap future buyback paths from past daily buyback returns."""
    returns = daily["buyback"].pct_change().dropna().to_numpy()
    if len(returns) < MIN_RETURNS or buyback_now <= 0 or sell_now <= 0:
        return None
    rng = np.random.default_rng(1_000_003 + horizon_days)
    draws = rng.choice(returns, size=(paths, horizon_days), replace=True)
    multipliers = np.cumprod(1.0 + draws, axis=1)

    hold_pct = (multipliers[:, -1] - 1) * 100
    buy_pct = (multipliers[:, -1] * buyback_now / sell_now - 1) * 100

    p10, p50, p90 = np.percentile(multipliers, [10, 50, 90], axis=0)
    fan = [
        {
            "day": day,
            "p10": round(float((p10[day - 1] - 1) * 100), 2),
            "median": round(float((p50[day - 1] - 1) * 100), 2),
            "p90": round(float((p90[day - 1] - 1) * 100), 2),
        }
        for day in range(1, horizon_days + 1)
    ]
    return {
        "paths": int(paths),
        "buy": _stats(buy_pct),
        "hold": _stats(hold_pct),
        "fan": fan,
    }


def simulate(
    df: pd.DataFrame,
    source: str,
    horizon_days: int,
    lookback_days: int,
    paths: int = PROJECTION_PATHS,
) -> dict:
    daily = daily_quotes(df, source)
    base = {
        "source": source,
        "horizon_days": horizon_days,
        "lookback_days": lookback_days,
        "as_of": None,
        "current": None,
        "history": {"from": None, "to": None, "days": 0},
        "buy": {"stats": None, "windows": []},
        "hold": {"stats": None, "windows": []},
        "projection": None,
        "warnings": [],
    }
    if daily.empty:
        base["warnings"].append("No price history yet for this asset.")
        return base

    raw = df[df["source"] == source].sort_values("fetched_at").iloc[-1]
    sell_now = float(daily["sell"].iloc[-1])
    buyback_now = float(daily["buyback"].iloc[-1])
    base["as_of"] = daily.index[-1].date().isoformat()
    base["current"] = {
        "sell": sell_now,
        "buyback": buyback_now,
        "fetched_at": pd.Timestamp(raw["fetched_at"]).strftime("%Y-%m-%d %H:%M:%S"),
    }
    base["history"] = {
        "from": daily.index[0].date().isoformat(),
        "to": daily.index[-1].date().isoformat(),
        "days": int(len(daily)),
    }

    for key, is_buy in (("buy", True), ("hold", False)):
        windows = _replay(daily, horizon_days, is_buy)
        base[key] = {
            "stats": _stats([w["pct"] for w in windows]),
            "windows": windows,
        }

    base["projection"] = _projection(daily, horizon_days, sell_now, buyback_now, paths)

    samples = base["buy"]["stats"]["samples"] if base["buy"]["stats"] else 0
    if samples == 0 and len(daily) <= horizon_days:
        base["warnings"].append(
            f"Needs at least {horizon_days + 1} days of price history to replay a "
            f"{horizon_days}-day hold; only {len(daily)} day(s) collected."
        )
    elif samples == 0:
        base["warnings"].append(
            f"No usable {horizon_days}-day windows: the history has gaps longer than "
            f"{MAX_EXIT_LAG_DAYS} days."
        )
    elif samples < MIN_REPLAY_SAMPLES:
        base["warnings"].append(
            f"Only {samples} historical {horizon_days}-day window(s) -- treat this as a hint, not a sample."
        )
    if base["projection"] is None:
        base["warnings"].append(
            "Not enough daily history for a forward projection yet."
        )
    return base
