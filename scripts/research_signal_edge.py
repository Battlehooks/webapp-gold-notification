"""Pre-registered check: does any simple BUY rule beat "buy any day" out of sample?

Run:
    python scripts/research_signal_edge.py
    python scripts/research_signal_edge.py --horizon 30 --holdout 0.3

Method, fixed before looking at the numbers:

* Data is the committed fixture (`tests/fixtures/daily_closes.csv.gz`), the same
  closes the backtest uses, so this is the market the app trades.
* Entry is the next day's close, exit is `horizon` days later, 40 bps charged on
  each side. Decision day t never sees t+1.
* The candidates are pre-registered: one baseline plus six rules taken from the
  signal research. None has a free parameter, so there is nothing to tune on the
  training split; the split exists to stop us reporting the best-looking decade.
* The first (1 - holdout) of each source's history is "seen" and the rest is
  "holdout". The decision is made on the holdout column only.
* A candidate is judged on mean forward return minus the same-period all-days
  mean (edge), with up-rate and tail share beside it. Small n is printed, not
  hidden.

This is not a model search. It answers one question: is there a simple,
explainable rule with a positive holdout edge? If the answer is no, that is the
result, and no amount of extra candidates changes it.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "services" / "market-data"))

from app import backtest  # noqa: E402
from app.costs import COST_BPS  # noqa: E402
from app.metrics import TAIL_THRESHOLD_PCT  # noqa: E402

HORIZONS = (7, 30, 90)
SOURCES = ("btc", "eth", "sol")


def features(close: pd.Series) -> pd.DataFrame:
    frame = pd.DataFrame({"close": close})
    frame["ret_30"] = close.pct_change(30)
    sma200 = close.rolling(200).mean()
    frame["sma200"] = sma200
    frame["slope"] = sma200 / sma200.shift(20) - 1.0
    delta = close.diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = (-delta.clip(upper=0)).rolling(14).mean()
    rs = gain / loss.replace(0, np.nan)
    frame["rsi"] = 100 - 100 / (1 + rs)
    return frame


CANDIDATES = {
    "always": lambda f: pd.Series(True, index=f.index),
    "above_sma200": lambda f: f["close"] > f["sma200"],
    "above_rising_sma200": lambda f: (f["close"] > f["sma200"]) & (f["slope"] > 0),
    "momentum_30d": lambda f: f["ret_30"] > 0,
    "dip_in_uptrend": lambda f: (f["close"] < f["sma200"]) & (f["slope"] > 0),
    "rsi_oversold": lambda f: f["rsi"] < 30,
    "rsi_overbought": lambda f: f["rsi"] > 70,
}


def forward_returns(close: pd.Series, horizon: int, cost_bps: float) -> np.ndarray:
    """Decision day i -> enter at i+1, exit at i+1+horizon. NaN where the
    window runs past the data."""
    values = close.to_numpy(dtype=float)
    n = values.size
    cost = cost_bps / 10_000.0
    out = np.full(n, np.nan)
    for i in range(n - 1 - horizon):
        entry = values[i + 1] * (1.0 + cost)
        exit_price = values[i + 1 + horizon] * (1.0 - cost)
        out[i] = (exit_price / entry - 1.0) * 100.0
    return out


def describe(values: np.ndarray) -> dict:
    values = values[~np.isnan(values)]
    if values.size == 0:
        return {"n": 0, "mean": None, "up": None, "tail": None}
    return {
        "n": int(values.size),
        "mean": round(float(values.mean()), 2),
        "up": round(float((values > 0).mean() * 100.0), 1),
        "tail": round(float((values < TAIL_THRESHOLD_PCT).mean() * 100.0), 1),
    }


def run(horizon: int, holdout: float, cost_bps: float) -> pd.DataFrame:
    frame = backtest.load_fixture(backtest.DEFAULT_FIXTURE)
    rows = []
    for source in SOURCES:
        close = (
            frame[frame["source"] == source]
            .set_index("day")["sell"]
            .sort_index()
            .astype(float)
        )
        if len(close) < 300:
            continue
        fwd = forward_returns(close, horizon, cost_bps)
        feats = features(close)
        split = int(len(close) * (1.0 - holdout))
        mask_holdout = np.zeros(len(close), dtype=bool)
        mask_holdout[split:] = True
        baseline = describe(fwd[mask_holdout])
        for name, rule in CANDIDATES.items():
            selected = rule(feats).fillna(False).to_numpy() & mask_holdout
            stats = describe(fwd[selected])
            if stats["n"] == 0 or baseline["mean"] is None:
                edge = None
            else:
                edge = round(stats["mean"] - baseline["mean"], 2)
            rows.append(
                {
                    "source": source,
                    "rule": name,
                    "n": stats["n"],
                    "mean": stats["mean"],
                    "up": stats["up"],
                    "tail": stats["tail"],
                    "edge": edge,
                }
            )
    return pd.DataFrame(rows)


def render(table: pd.DataFrame, horizon: int, holdout: float) -> str:
    lines = [
        f"Horizon {horizon}d, holdout = last {holdout:.0%} of each source, "
        f"{COST_BPS:g} bps round trip.",
        "",
        "| Source | Rule | Days | Mean | Up | Tail < -20% | Edge vs any day |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for _, row in table.iterrows():
        lines.append(
            f"| {row['source']} | {row['rule']} | {row['n']} | {row['mean']}% "
            f"| {row['up']}% | {row['tail']}% | {row['edge']} |"
        )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--horizon", type=int, default=30, choices=HORIZONS)
    parser.add_argument("--holdout", type=float, default=0.3)
    parser.add_argument("--cost-bps", type=float, default=COST_BPS)
    args = parser.parse_args()
    table = run(args.horizon, args.holdout, args.cost_bps)
    print(render(table, args.horizon, args.holdout))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
