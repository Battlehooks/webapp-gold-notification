"""Stats + deterministic BUY/SELL/WAIT signal engine. Ported from the root
project's trend_summary.py (the historical-price-only parts -- no LLM, no
chart, no delivery; narration lives in Insight, alerts in Notification).
"""
from __future__ import annotations

import math
import sqlite3

import numpy as np
import pandas as pd

LOOKBACK_DAYS = 30

# The 200-day regime gate needs 200 closes plus a 20-day slope, so the signal
# endpoints load ~9 months of daily closes. The 30d statistics stay locked to
# the last LOOKBACK_DAYS points regardless.
SIGNAL_TREND_HISTORY_DAYS = 260
SMA_SHORT_DAYS = 20
SMA_LONG_DAYS = 50
SMA_SLOPE_LOOKBACK_DAYS = 10
# Long-term regime: price versus its 200-day average, and whether that average
# has risen or fallen over the last 20 trading days.
SMA_LONG_TERM_DAYS = 200
SMA_LONG_TERM_SLOPE_LOOKBACK_DAYS = 20
MACD_FAST_DAYS = 12
MACD_SLOW_DAYS = 26
MACD_SIGNAL_DAYS = 9
ATR_WINDOW_DAYS = 14
VOLATILITY_WINDOW_DAYS = 20

SOURCE_META = {
    "pegadaian": {"display": "Pegadaian", "unit_suffix": "/g"},
    "indogold": {"display": "IndoGold (Antam retail)", "unit_suffix": "/g"},
    "btc": {"display": "BTC", "unit_suffix": ""},
    "eth": {"display": "ETH", "unit_suffix": ""},
    "sol": {"display": "SOL", "unit_suffix": ""},
    "usdt": {"display": "USD (USDT/IDR)", "unit_suffix": ""},
}

GROUPS = {
    "gold": {"sources": ["pegadaian"]},
    "crypto": {"sources": ["btc", "eth", "sol", "indogold"]},
    "fx": {"sources": ["usdt"]},
}

# Gold-in-IDR sources that the gold-vs-rupiah decomposition accepts, the FX
# source used as the USD/IDR stand-in, and the look-back windows (days).
GOLD_SOURCES = ("pegadaian", "indogold")
DECOMPOSITION_FX_SOURCE = "usdt"
DECOMPOSITION_WINDOWS_DAYS = (7, 30)

DEFAULT_PRICE_VS_AVG_THRESHOLD_PCT = 3.0
# Per-source override of the +-% band for the price-vs-30d-average vote.
PRICE_VS_AVG_THRESHOLD_PCT = {"usdt": 1.0, "crypto-usdc": 1.0}

# Momentum = the direction RSI-14 moved over the last week. A cheap asset
# whose RSI is still dropping is a falling knife; one whose RSI has turned up
# is the "lower price, early turn" case. Three days re-enables BUY on a
# two-day bounce inside a crash; a week is the shortest window that stayed
# blocked through the November decline and still turned two days after the low.
MOMENTUM_RSI_DAYS = 7
MOMENTUM_RSI_DELTA_THRESHOLD = 5.0
# RSI saturates near the floor in a sustained decline: its 7-day change can read
# "flat" even while the asset keeps making lower lows. At or below this level,
# in a confirmed downtrend, a flat reading is treated as still falling.
MOMENTUM_RSI_SATURATION_LEVEL = 30.0


def load_frame(conn: sqlite3.Connection, sources: list[str], days: int = LOOKBACK_DAYS) -> pd.DataFrame:
    placeholders = ",".join("?" for _ in sources)
    return pd.read_sql_query(
        f"SELECT source, sell, buyback, fetched_at FROM prices "
        f"WHERE source IN ({placeholders}) AND fetched_at >= datetime('now', ?) "
        f"ORDER BY fetched_at",
        conn,
        params=(*sources, f"-{days} days"),
        parse_dates=["fetched_at"],
    )


def load_daily_frame(
    conn: sqlite3.Connection, sources: list[str], days: int = SIGNAL_TREND_HISTORY_DAYS
) -> pd.DataFrame:
    """One close per source per calendar day: the last `sell`/`buyback` of each
    day. Crypto is logged every minute, so a 120-day signal window would mean
    ~170k raw rows per source; this groups in SQL and returns ~120. The result
    feeds compute_stats() unchanged (it resamples to days anyway)."""
    placeholders = ",".join("?" for _ in sources)
    return pd.read_sql_query(
        f"SELECT p.source, p.sell, p.buyback, p.fetched_at FROM prices p "
        f"JOIN (SELECT source, substr(fetched_at, 1, 10) AS day, MAX(fetched_at) AS last_at "
        f"      FROM prices WHERE source IN ({placeholders}) AND fetched_at >= datetime('now', ?) "
        f"      GROUP BY source, substr(fetched_at, 1, 10)) q "
        f"  ON p.source = q.source AND p.fetched_at = q.last_at "
        f"ORDER BY p.fetched_at",
        conn,
        params=(*sources, f"-{days} days"),
        parse_dates=["fetched_at"],
    )


def _round_or_none(value, digits: int = 2) -> float | None:
    """Round a float for JSON, mapping NaN/inf/missing to None."""
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return round(number, digits)


def _rsi(returns: pd.Series, window: int = 14) -> float | None:
    if len(returns) < window:
        return None
    gains = returns.clip(lower=0)
    losses = -returns.clip(upper=0)
    avg_gain = gains.tail(window).mean()
    avg_loss = losses.tail(window).mean()
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return round(100 - 100 / (1 + rs), 1)


def _momentum_label(delta: float | None) -> str | None:
    if delta is None:
        return None
    if delta >= MOMENTUM_RSI_DELTA_THRESHOLD:
        return "rising"
    if delta <= -MOMENTUM_RSI_DELTA_THRESHOLD:
        return "falling"
    return "flat"


def compute_rule_signal(s: dict, source: str | None = None) -> dict:
    """Deterministic BUY/SELL/WAIT from already-computed indicators. Three
    mean-reversion +-1 votes (RSI, 30d percentile rank, price vs 30d average).
    Score >=2 -> BUY, <=-2 -> SELL, otherwise WAIT. The price-vs-average band
    depends on `source` (see PRICE_VS_AVG_THRESHOLD_PCT).

    Momentum (RSI-14 moved `MOMENTUM_RSI_DELTA_THRESHOLD` points over the last
    `MOMENTUM_RSI_DAYS`) is a confirmation gate on the BUY side only: a cheap
    asset whose momentum is still falling stays WAIT instead of BUY. SELL is
    left on the original three votes -- an expensive asset can still be sold
    while momentum is rising. A pinned, deeply oversold RSI in a confirmed
    downtrend counts as still falling (see MOMENTUM_RSI_SATURATION_LEVEL).

    The long-term regime is the only trend measure that votes: price below a
    falling 200-day average is a confirmed bear market, and BUY is withheld.
    On 2017-2026 BTC/ETH/SOL that cut the share of >20% losses over the next
    30 days roughly in half (BTC 10.1% -> 4.5%, ETH 23.0% -> 18.6%) without
    pretending to improve average returns. Price below a *rising* 200-day
    average is a pullback, not a bear market, so it is left alone."""
    threshold = PRICE_VS_AVG_THRESHOLD_PCT.get(source, DEFAULT_PRICE_VS_AVG_THRESHOLD_PCT)
    score = 0
    reasons: list[str] = []
    available = 0

    if s["pct_rank_30d"] is not None:
        available += 1
        if s["pct_rank_30d"] <= 25:
            score += 1
            reasons.append(f"near its 30d low ({s['pct_rank_30d']:.0f}th percentile)")
        elif s["pct_rank_30d"] >= 75:
            score -= 1
            reasons.append(f"near its 30d high ({s['pct_rank_30d']:.0f}th percentile)")

    if s["price_vs_avg30_pct"] is not None:
        available += 1
        if s["price_vs_avg30_pct"] <= -threshold:
            score += 1
            reasons.append(f"{abs(s['price_vs_avg30_pct']):.1f}% below its 30d average")
        elif s["price_vs_avg30_pct"] >= threshold:
            score -= 1
            reasons.append(f"{s['price_vs_avg30_pct']:.1f}% above its 30d average")

    if s["rsi_14"] is not None:
        available += 1
        if s["rsi_14"] < 30:
            score += 1
            reasons.append(f"RSI {s['rsi_14']:.0f} (oversold)")
        elif s["rsi_14"] > 70:
            score -= 1
            reasons.append(f"RSI {s['rsi_14']:.0f} (overbought)")

    momentum = 0
    delta = s.get("rsi_14_delta_7d")
    if delta is not None:
        if delta >= MOMENTUM_RSI_DELTA_THRESHOLD:
            momentum = 1
        elif delta <= -MOMENTUM_RSI_DELTA_THRESHOLD:
            momentum = -1

    # Deep-oversold saturation: a pinned RSI reads flat but is not turning up.
    # Only in a confirmed downtrend, so a genuine bottom (trend no longer down)
    # is still allowed to turn.
    saturated = (
        momentum == 0
        and delta is not None
        and s.get("trend") == "down"
        and s.get("rsi_14") is not None
        and s["rsi_14"] <= MOMENTUM_RSI_SATURATION_LEVEL
    )
    if saturated:
        momentum = -1

    # A positive momentum note only belongs on a BUY; a negative one is worth
    # saying even when the signal is WAIT, because it is the reason for WAIT.
    if momentum > 0 and score >= 2:
        reasons.append(f"momentum turning up (RSI {delta:+.0f} pts in {MOMENTUM_RSI_DAYS}d)")
    elif saturated:
        reasons.append(
            f"momentum still falling (RSI pinned at {s['rsi_14']:.0f} in a downtrend)"
        )
    elif momentum < 0:
        reasons.append(f"momentum still falling (RSI {delta:+.0f} pts in {MOMENTUM_RSI_DAYS}d)")

    # Trend context is explanatory for the 50-day line; only the 200-day
    # regime below gates BUY.
    trend = s.get("trend")
    long_trend = s.get("long_trend")
    if score >= 2 and trend == "up":
        reasons.append("price is above a rising 50-day average (uptrend)")
    elif score >= 2 and momentum >= 0 and trend == "down":
        if long_trend == "up":
            reasons.append(
                "note: price is below a falling 50-day average inside a rising "
                "200-day trend, so this is a pullback in an uptrend"
            )
        elif long_trend != "down":
            reasons.append(
                "note: price is below a falling 50-day average, so this is a "
                "counter-trend bounce"
            )

    if available < 2:
        return {
            "signal": "WAIT",
            "signal_reasons": [
                f"only {s['days_of_data']} day(s) of history so far -- "
                "not enough for a reliable signal"
            ],
        }

    # BUY-side safety gates. Both leave SELL on the three votes.
    withheld: list[str] = []
    if score >= 2 and momentum < 0:
        withheld.append(
            "BUY withheld -- momentum is still falling, so this looks like a "
            "downtrend rather than a dip"
        )
    if score >= 2 and long_trend == "down":
        withheld.append(
            "BUY withheld -- price is below a falling 200-day average, a "
            "confirmed long-term downtrend"
        )
    if withheld:
        return {"signal": "WAIT", "signal_reasons": reasons + withheld}

    if not reasons:
        reasons = ["no indicator crossed its threshold -- price sitting in a neutral zone"]
    if score >= 2:
        signal = "BUY"
    elif score <= -2:
        signal = "SELL"
    else:
        signal = "WAIT"
    return {"signal": signal, "signal_reasons": reasons}


def compute_stats(df: pd.DataFrame) -> dict:
    stats: dict[str, dict] = {}
    for source, grp in df.groupby("source"):
        daily = grp.set_index("fetched_at")["sell"].resample("D").last().dropna()
        if daily.empty:
            continue
        latest = float(daily.iloc[-1])
        # The 30-day statistics are pinned to the last LOOKBACK_DAYS closes,
        # even though the frame may carry SIGNAL_TREND_HISTORY_DAYS for trend.
        window30 = daily.tail(LOOKBACK_DAYS)

        def pct_change_over(days_back: int) -> float | None:
            cutoff = daily.index[-1] - np.timedelta64(days_back, "D")
            past = daily[daily.index <= cutoff]
            if past.empty:
                return None
            base = float(past.iloc[-1])
            return round((latest - base) / base * 100, 2) if base else None

        returns = daily.pct_change().dropna()
        min_30d = float(window30.min())
        max_30d = float(window30.max())
        avg_30d = round(float(window30.mean()), 2)
        rsi_14 = _rsi(returns)
        rsi_14_prev = (
            _rsi(returns.iloc[:-MOMENTUM_RSI_DAYS])
            if len(returns) >= 14 + MOMENTUM_RSI_DAYS
            else None
        )
        rsi_14_delta_7d = (
            round(rsi_14 - rsi_14_prev, 1)
            if rsi_14 is not None and rsi_14_prev is not None
            else None
        )

        # Trend: where price sits versus its 20/50-day averages, and the
        # direction of the 50-day average itself. The slope needs 60 daily
        # closes, so it is None on shorter histories rather than guessed.
        sma20_raw = (
            float(daily.rolling(SMA_SHORT_DAYS).mean().iloc[-1])
            if len(daily) >= SMA_SHORT_DAYS
            else None
        )
        sma50_raw = (
            float(daily.rolling(SMA_LONG_DAYS).mean().iloc[-1])
            if len(daily) >= SMA_LONG_DAYS
            else None
        )
        sma50_prev_raw = (
            float(
                daily.rolling(SMA_LONG_DAYS)
                .mean()
                .iloc[-1 - SMA_SLOPE_LOOKBACK_DAYS]
            )
            if len(daily) >= SMA_LONG_DAYS + SMA_SLOPE_LOOKBACK_DAYS
            else None
        )
        price_vs_sma20_pct = (
            _round_or_none((latest / sma20_raw - 1) * 100)
            if sma20_raw and not math.isnan(sma20_raw)
            else None
        )
        price_vs_sma50_pct = (
            _round_or_none((latest / sma50_raw - 1) * 100)
            if sma50_raw and not math.isnan(sma50_raw)
            else None
        )
        sma20_vs_sma50_pct = (
            _round_or_none((sma20_raw / sma50_raw - 1) * 100)
            if sma20_raw and sma50_raw
            and not math.isnan(sma20_raw) and not math.isnan(sma50_raw)
            else None
        )
        sma50_slope_pct = (
            _round_or_none((sma50_raw / sma50_prev_raw - 1) * 100)
            if sma50_raw and sma50_prev_raw
            and not math.isnan(sma50_raw) and not math.isnan(sma50_prev_raw)
            else None
        )
        trend = None
        if sma50_raw is not None and sma50_slope_pct is not None:
            if latest > sma50_raw and sma50_slope_pct > 0:
                trend = "up"
            elif latest < sma50_raw and sma50_slope_pct < 0:
                trend = "down"
            else:
                trend = "flat"

        # Long-term regime: the 200-day average and the direction it has moved
        # over the last 20 daily closes. Below a falling 200-day average is a
        # confirmed bear market, which is the one case that withholds BUY.
        sma200_raw = (
            float(daily.rolling(SMA_LONG_TERM_DAYS).mean().iloc[-1])
            if len(daily) >= SMA_LONG_TERM_DAYS
            else None
        )
        sma200_prev_raw = (
            float(
                daily.rolling(SMA_LONG_TERM_DAYS)
                .mean()
                .iloc[-1 - SMA_LONG_TERM_SLOPE_LOOKBACK_DAYS]
            )
            if len(daily) >= SMA_LONG_TERM_DAYS + SMA_LONG_TERM_SLOPE_LOOKBACK_DAYS
            else None
        )
        price_vs_sma200_pct = (
            _round_or_none((latest / sma200_raw - 1) * 100)
            if sma200_raw and not math.isnan(sma200_raw)
            else None
        )
        sma200_slope_pct = (
            _round_or_none((sma200_raw / sma200_prev_raw - 1) * 100)
            if sma200_raw and sma200_prev_raw
            and not math.isnan(sma200_raw) and not math.isnan(sma200_prev_raw)
            else None
        )
        long_trend = None
        if sma200_raw is not None and sma200_slope_pct is not None:
            if latest > sma200_raw and sma200_slope_pct > 0:
                long_trend = "up"
            elif latest < sma200_raw and sma200_slope_pct < 0:
                long_trend = "down"
            else:
                long_trend = "flat"

        # Momentum: raw price change at three horizons plus MACD. The RSI
        # slope stays the BUY-side gate; these add context and display detail.
        macd_hist_pct = None
        if len(daily) >= MACD_SLOW_DAYS:
            ema_fast = daily.ewm(span=MACD_FAST_DAYS, adjust=False).mean()
            ema_slow = daily.ewm(span=MACD_SLOW_DAYS, adjust=False).mean()
            macd = ema_fast - ema_slow
            signal_line = macd.ewm(span=MACD_SIGNAL_DAYS, adjust=False).mean()
            macd_hist_pct = _round_or_none(
                (macd.iloc[-1] - signal_line.iloc[-1]) / latest * 100, 3
            )

        # Volatility: average absolute daily move (ATR-like, as % of price)
        # and the 20-day standard deviation of returns.
        atr_pct_14 = None
        if len(daily) >= ATR_WINDOW_DAYS + 1:
            atr = daily.diff().abs().tail(ATR_WINDOW_DAYS).mean()
            atr_pct_14 = _round_or_none(atr / latest * 100)
        volatility_20d_pct = (
            _round_or_none(returns.tail(VOLATILITY_WINDOW_DAYS).std() * 100, 3)
            if len(returns) >= 2
            else None
        )

        s = {
            "latest_sell_idr": latest,
            "pct_change_7d": pct_change_over(7),
            "pct_change_14d": pct_change_over(14),
            "pct_change_30d": pct_change_over(30),
            "min_30d": min_30d,
            "max_30d": max_30d,
            "avg_30d": avg_30d,
            "volatility_daily_pct": (
                round(float(returns.std() * 100), 3) if len(returns) > 1 else None
            ),
            "volatility_20d_pct": volatility_20d_pct,
            "days_of_data": int(len(daily)),
            "rsi_14": rsi_14,
            "rsi_14_delta_7d": rsi_14_delta_7d,
            "momentum": _momentum_label(rsi_14_delta_7d),
            "macd_hist_pct": macd_hist_pct,
            "atr_pct_14": atr_pct_14,
            "sma_20": _round_or_none(sma20_raw),
            "sma_50": _round_or_none(sma50_raw),
            "price_vs_sma20_pct": price_vs_sma20_pct,
            "price_vs_sma50_pct": price_vs_sma50_pct,
            "sma20_vs_sma50_pct": sma20_vs_sma50_pct,
            "sma50_slope_pct": sma50_slope_pct,
            "trend": trend,
            "sma_200": _round_or_none(sma200_raw),
            "price_vs_sma200_pct": price_vs_sma200_pct,
            "sma200_slope_pct": sma200_slope_pct,
            "long_trend": long_trend,
            "pct_rank_30d": (
                round((latest - min_30d) / (max_30d - min_30d) * 100, 1)
                if len(window30) >= 3 and max_30d != min_30d
                else None
            ),
            "price_vs_avg30_pct": (
                round((latest - avg_30d) / avg_30d * 100, 2)
                if len(window30) >= 5 and avg_30d
                else None
            ),
        }
        s.update(compute_rule_signal(s, source))
        stats[source] = s
    return stats


def daily_closes(df: pd.DataFrame, source: str) -> pd.Series:
    """Per-day last `sell` of one source from a load_frame() result. Same
    resample as compute_stats. Empty Series if the source has no rows."""
    grp = df[df["source"] == source]
    if grp.empty:
        return pd.Series(dtype="float64")
    return grp.set_index("fetched_at")["sell"].resample("D").last().dropna()


def compute_decomposition(
    gold_daily: pd.Series,
    fx_daily: pd.Series,
    windows_days: tuple[int, ...] = DECOMPOSITION_WINDOWS_DAYS,
) -> dict:
    """Split a gold-in-IDR move into 'gold itself' (priced in USD) and 'rupiah'
    (USD/IDR). Identity: (1 + idr_pct/100) = (1 + gold_usd_pct/100) *
    (1 + usdidr_pct/100). It is multiplicative, not additive.

    Days present in only one series are skipped (inner join). Days with a
    non-positive or non-finite price are skipped too, so every division is safe.
    """
    empty = {
        "as_of": None,
        "latest": None,
        "windows": {f"{n}d": None for n in windows_days},
    }
    if gold_daily.empty or fx_daily.empty:
        return empty

    aligned = pd.DataFrame({"gold": gold_daily, "fx": fx_daily})
    aligned = aligned[((aligned > 0) & (aligned < float("inf"))).all(axis=1)]
    if len(aligned) < 2:
        return empty
    aligned = aligned.sort_index()

    latest_day = aligned.index[-1]
    g1 = float(aligned["gold"].iloc[-1])
    u1 = float(aligned["fx"].iloc[-1])
    gold_usd1 = g1 / u1
    result = {
        "as_of": latest_day.date().isoformat(),
        "latest": {"gold_idr": g1, "usdidr": u1, "gold_usd": round(gold_usd1, 2)},
        "windows": {},
    }

    for n in windows_days:
        cutoff = latest_day - np.timedelta64(n, "D")
        past = aligned[aligned.index <= cutoff]
        if past.empty:
            result["windows"][f"{n}d"] = None
            continue
        base_day = past.index[-1]
        g0 = float(past["gold"].iloc[-1])
        u0 = float(past["fx"].iloc[-1])
        gold_usd0 = g0 / u0
        result["windows"][f"{n}d"] = {
            "base_date": base_day.date().isoformat(),
            "idr_pct": round((g1 / g0 - 1) * 100, 2),
            "gold_usd_pct": round((gold_usd1 / gold_usd0 - 1) * 100, 2),
            "usdidr_pct": round((u1 / u0 - 1) * 100, 2),
        }
    return result


def detect_sudden_move(
    conn: sqlite3.Connection, sources: list[str], pct_threshold: float, window_min: int
) -> dict | None:
    """Biggest qualifying move among `sources` over the last `window_min`
    minutes, or None if nothing crosses `pct_threshold`. Stateless -- cooldown
    tracking is the Notification service's job, not this service's."""
    from app import db

    best = None
    for source in sources:
        current = db.previous_price(conn, source)
        baseline = db.price_before(conn, source, window_min)
        if not current or not baseline or not baseline["sell"]:
            continue
        pct = (current["sell"] - baseline["sell"]) / baseline["sell"] * 100
        if abs(pct) >= pct_threshold and (best is None or abs(pct) > abs(best["pct"])):
            best = {"source": source, "pct": round(pct, 2)}
    return best
