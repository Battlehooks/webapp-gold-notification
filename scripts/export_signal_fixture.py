"""Write the committed daily-close fixture the signal backtest replays.

    python scripts/export_signal_fixture.py
    python scripts/export_signal_fixture.py --days 4000 --gold-days 400
    python scripts/export_signal_fixture.py --out /tmp/daily_closes.csv.gz

Reuses the same upstreams as `seed_signal_history.py`, so the fixture is the data
the app actually trades rather than a proxy: Indodax daily candles for crypto and
USD/IDR, Pegadaian's own chart API for gold (which carries a real jual/beli
spread). IndoGold is skipped because it has no public daily history.

Indodax candles come back close-only, so `sell == buyback`. That is exactly why
the backtest applies an explicit trading cost instead of trusting the spread in
the file; see `app/backtest.py`.

The gzip is written with mtime 0 and prices rounded to 2 dp, so the file hash
changes only when the data does. `tests/fixtures/expected_metrics.json` freezes
that hash, and the backtest test fails if the fixture is swapped without
regenerating the expectations.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

# The repo-root scripts directory, so `seed_signal_history` imports as a module.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from seed_signal_history import INDODAX_SYMBOLS, fetch_indodax, fetch_pegadaian  # noqa: E402

DEFAULT_OUT = (
    Path(__file__).resolve().parents[1]
    / "services"
    / "market-data"
    / "tests"
    / "fixtures"
    / "daily_closes.csv.gz"
)
CRYPTO_SOURCES = tuple(INDODAX_SYMBOLS)


def collect(crypto_days: int, gold_days: int) -> pd.DataFrame:
    rows: list[tuple[str, str, float, float]] = []
    for source in CRYPTO_SOURCES:
        pairs = fetch_indodax(INDODAX_SYMBOLS[source], crypto_days)
        rows.extend((day, source, close, close) for day, close in pairs)
    rows.extend(
        (day, "pegadaian", sell, buyback)
        for day, sell, buyback in fetch_pegadaian(gold_days)
    )
    df = pd.DataFrame(rows, columns=["day", "source", "sell", "buyback"])
    df = df[(df["sell"] > 0) & (df["buyback"] > 0)]
    # Today's candle is still forming; the live service reads the ticker for it.
    today = datetime.now(timezone.utc).date().isoformat()
    df = df[df["day"] < today]
    df["sell"] = df["sell"].round(2)
    df["buyback"] = df["buyback"].round(2)
    return df.sort_values(["source", "day"]).reset_index(drop=True)


def write(df: pd.DataFrame, out: Path) -> tuple[str, int]:
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("wb") as raw:
        # mtime 0 keeps the bytes (and so the hash) stable across runs.
        with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as fh:
            df.to_csv(fh, index=False, lineterminator="\n")
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    return digest, out.stat().st_size


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--days", type=int, default=4000, help="crypto look-back (default 4000)")
    parser.add_argument("--gold-days", type=int, default=400, help="Pegadaian window (default 400)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help=f"output path (default {DEFAULT_OUT})")
    args = parser.parse_args()

    df = collect(args.days, args.gold_days)
    if df.empty:
        print("No rows collected; nothing written.")
        return 1

    digest, size = write(df, args.out)
    print(f"Wrote {len(df)} rows to {args.out} ({size / 1024:.0f} KiB)")
    print(f"sha256 {digest}\n")
    for source, grp in df.groupby("source"):
        print(
            f"{source:10} {len(grp):5} rows  {grp['day'].iloc[0]} .. {grp['day'].iloc[-1]}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
