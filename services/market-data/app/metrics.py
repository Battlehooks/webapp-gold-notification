"""Forward-return summary shared by the backtest and the live record.

Keeping one definition matters: the report and the asset page must agree on
what "up-rate", "median" and "tail loss" mean, and on where the tail threshold
sits.
"""
from __future__ import annotations

import numpy as np

TAIL_THRESHOLD_PCT = -20.0
BOOTSTRAP_DRAWS = 500
BOOTSTRAP_SEED = 20261201


def block_bootstrap_mean(values: np.ndarray, block: int) -> list[float] | None:
    """95% interval for the mean, resampling blocks of `block` days so that
    overlapping forward windows are not treated as independent."""
    a = np.asarray(values, dtype=float)
    n = a.size
    block = max(2, min(block, n))
    if n < 2 * block:
        return None
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    n_blocks = int(np.ceil(n / block))
    starts = rng.integers(0, n - block + 1, size=(BOOTSTRAP_DRAWS, n_blocks))
    idx = (starts[:, :, None] + np.arange(block)).reshape(BOOTSTRAP_DRAWS, -1)[:, :n]
    means = a[idx].mean(axis=1)
    lo, hi = np.percentile(means, [2.5, 97.5])
    return [round(float(lo), 2), round(float(hi), 2)]


def describe(values, block: int) -> dict | None:
    a = np.asarray(values, dtype=float)
    if a.size == 0:
        return None
    return {
        "days": int(a.size),
        "up_rate": round(float((a > 0).mean() * 100.0), 1),
        "median": round(float(np.median(a)), 2),
        "mean": round(float(a.mean()), 2),
        "p10": round(float(np.percentile(a, 10)), 2),
        "tail_loss_rate": round(float((a < TAIL_THRESHOLD_PCT).mean() * 100.0), 1),
        "mean_ci": block_bootstrap_mean(a, block),
    }
