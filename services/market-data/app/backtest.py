"""Point-in-time backtest of the deployed BUY/SELL/WAIT rule.

The point of this module is that it does not reimplement the rule. For every
evaluable day it hands the last `WARMUP_DAYS` closes to the production
`signals.compute_stats` path and reads the label back, so the backtest cannot
drift away from what the app actually says.

Conventions that keep the numbers honest:

* **Point in time.** The frame ends at day *t*. Nothing after *t* is visible.
* **Warm-up.** A day is only judged once the full 260-day window exists, so the
  200-day gate is being tested as deployed rather than a partial version of it.
* **Act next day.** The trade happens at *t + 1*'s close, not *t*'s, so the
  backtest cannot "know" the close before acting.
* **Pay to trade.** Entry pays `sell`, exit receives `buyback`, and `--cost-bps`
  is charged on each side. Backfilled Indodax candles have `sell == buyback`,
  so the cost is the only thing standing between this report and a zero-friction
  fiction.
* **Report against a baseline.** Every label is compared with the same metric
  for all days. Crypto drifts; without the baseline, drift reads as skill.
* **Overlapping windows.** A 30-day window overlaps the next 29, so intervals
  come from a block bootstrap with block length = horizon.

Run:
    cd services/market-data
    python -m app.backtest                       # print the report
    python -m app.backtest --write-expected      # refreeze ground truth
    python -m app.backtest --write-doc           # regenerate docs report
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from app import metrics, signals
from app.costs import COST_BPS

SERVICE_DIR = Path(__file__).resolve().parents[1]
DEFAULT_FIXTURE = SERVICE_DIR / "tests" / "fixtures" / "daily_closes.csv.gz"
DEFAULT_EXPECTED = SERVICE_DIR / "tests" / "fixtures" / "expected_metrics.json"


def _repo_root() -> Path | None:
    """The checkout root, or None inside the built image. The image ships
    `app/` and mounts `tests/`, so there is no repo root to walk up to."""
    for parent in SERVICE_DIR.parents:
        if (parent / "docs").is_dir() and (parent / "services").is_dir():
            return parent
    return None


REPO_ROOT = _repo_root()
DEFAULT_DOC = (REPO_ROOT or SERVICE_DIR) / "docs" / "signal-validation-report.md"

# Cost lives in app/costs.py so the backtest and the live record charge the
# same thing. Pegadaian's fixture keeps its real jual/beli spread on top.
WARMUP_DAYS = signals.SIGNAL_TREND_HISTORY_DAYS
HORIZONS = (7, 30, 90)
BACKTEST_SOURCES = ("btc", "eth", "sol", "pegadaian")
TAIL_THRESHOLD_PCT = metrics.TAIL_THRESHOLD_PCT
MAX_EXIT_LAG_DAYS = 3
LABELS = ("BUY", "SELL", "WAIT")
TOLERANCE = {"tail_loss_rate_pp": 1.5, "mean_pct": 0.5}


def fixture_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_fixture(path: Path) -> pd.DataFrame:
    """Read the committed gzip into the shape `load_daily_frame` returns, so the
    production path consumes it without knowing where it came from."""
    df = pd.read_csv(path)
    day_text = df["day"].astype(str)
    df["day"] = pd.to_datetime(day_text)
    df["fetched_at"] = pd.to_datetime(day_text + " 23:59:00")
    return df.sort_values(["source", "day"]).reset_index(drop=True)


def window_at(rows: pd.DataFrame, day, days: int = WARMUP_DAYS) -> pd.DataFrame:
    """The closes a live call would see on `day`: at most `days` rows, and none
    dated after it. Rows must be sorted by day with one row per day."""
    end = int(rows["day"].searchsorted(day, side="right"))
    return rows.iloc[max(0, end - days):end]


def replay(
    df: pd.DataFrame,
    source: str,
    horizons: tuple[int, ...] = HORIZONS,
    cost_bps: float = COST_BPS,
    warmup: int = WARMUP_DAYS,
) -> pd.DataFrame:
    """One row per (decision day, horizon). `signal` is the deployed label,
    `ungated` is the same rule with the 200-day gate switched off, obtained by
    re-calling the production rule rather than duplicating it."""
    rows = df[df["source"] == source].reset_index(drop=True)
    columns = ["day", "horizon", "signal", "ungated", "long_trend", "fwd_pct"]
    if rows.empty:
        return pd.DataFrame(columns=columns)

    days = rows["day"].to_numpy()
    cost = cost_bps / 10_000.0
    out: list[dict] = []

    for i in range(warmup, len(days) - 1):
        window = window_at(rows, days[i], warmup)
        stats = signals.compute_stats(window)[source]

        gated = stats["signal"]
        ungated = signals.compute_rule_signal(
            {**stats, "long_trend": None}, source
        )["signal"]

        entry_day = days[i + 1]
        entry = rows.iloc[int(np.searchsorted(days, entry_day, side="left"))]
        entry_price = float(entry["sell"]) * (1.0 + cost)
        if entry_price <= 0:
            continue

        for horizon in horizons:
            target = entry_day + np.timedelta64(horizon, "D")
            j = int(np.searchsorted(days, target, side="left"))
            if j >= len(days):
                continue
            lag = (days[j] - target) / np.timedelta64(1, "D")
            if lag > MAX_EXIT_LAG_DAYS:
                continue
            exit_price = float(rows.iloc[j]["buyback"]) * (1.0 - cost)
            out.append(
                {
                    "day": days[i],
                    "horizon": horizon,
                    "signal": gated,
                    "ungated": ungated,
                    "long_trend": stats.get("long_trend"),
                    "fwd_pct": round((exit_price / entry_price - 1.0) * 100.0, 2),
                }
            )

    return pd.DataFrame(out, columns=columns)


_block_bootstrap_mean = metrics.block_bootstrap_mean
_describe = metrics.describe


def _episode_counts(labels) -> dict[str, int]:
    """Count runs of each label. 812 consecutive BUY days are one decision to
    act, not 812 independent observations."""
    counts = {label: 0 for label in LABELS}
    previous = None
    for label in labels:
        if label != previous:
            counts[label] = counts.get(label, 0) + 1
        previous = label
    return counts


def summarise(
    df: pd.DataFrame,
    replay_df: pd.DataFrame,
    sources: tuple[str, ...],
    horizons: tuple[int, ...],
    cost_bps: float,
    fixture_sha: str,
) -> dict:
    summary = {
        "fixture_sha256": fixture_sha,
        "cost_bps": cost_bps,
        "warmup_days": WARMUP_DAYS,
        "tail_threshold_pct": TAIL_THRESHOLD_PCT,
        "horizons": list(horizons),
        "tolerance": TOLERANCE,
        "sources": {},
    }
    for source in sources:
        rows = df[df["source"] == source]
        entry = {
            "from": rows["day"].min().date().isoformat(),
            "to": rows["day"].max().date().isoformat(),
            "days": int(rows["day"].nunique()),
            "horizons": {},
        }
        for horizon in horizons:
            sub = replay_df[
                (replay_df["source"] == source) & (replay_df["horizon"] == horizon)
            ].sort_values("day")
            if sub.empty:
                continue
            baseline = _describe(sub["fwd_pct"].to_numpy(), horizon)
            sections = {}
            for name, column in (("gated", "signal"), ("ungated", "ungated")):
                episodes = _episode_counts(sub[column].tolist())
                per_label = {}
                for label in LABELS:
                    stats = _describe(sub.loc[sub[column] == label, "fwd_pct"].to_numpy(), horizon)
                    if stats is None:
                        continue
                    stats["episodes"] = episodes[label]
                    stats["edge_mean_pct"] = round(stats["mean"] - baseline["mean"], 2)
                    stats["edge_up_rate_pp"] = round(
                        stats["up_rate"] - baseline["up_rate"], 1
                    )
                    per_label[label] = stats
                sections[name] = per_label
            entry["horizons"][str(horizon)] = {
                "baseline": baseline,
                **sections,
            }
        summary["sources"][source] = entry
    return summary


def _cell(value, suffix: str = "") -> str:
    if value is None:
        return "n/a"
    return f"{value}{suffix}"


def render_report(summary: dict) -> str:
    sources = list(summary["sources"])
    horizons = summary["horizons"]
    lines = [
        "# Signal validation report",
        "",
        "Generated by `python -m app.backtest --write-doc`. Do not edit by hand;",
        "regenerate it when the fixture, the cost model or the rule changes.",
        "",
        f"Fixture: `tests/fixtures/daily_closes.csv.gz`, sha256 `{summary['fixture_sha256']}`.",
        f"Cost: {summary['cost_bps']:g} bps per round trip. Warm-up: "
        f"{summary['warmup_days']} days. Tail threshold: "
        f"{summary['tail_threshold_pct']:g}%.",
        "",
        "The rule is replayed through `compute_stats` and `compute_rule_signal`",
        "unchanged. Entry is the next day's `sell`, exit is `buyback`. Crypto rows",
        "in the fixture are close-only (Indodax publishes no bid/ask in daily",
        "candles), so the cost model, not the file, supplies the friction.",
        "",
        "## Coverage",
        "",
        "`Evaluated` is the number of days that survive the warm-up and still have",
        "a 30-day exit inside the fixture. It is the sample size, not the span.",
        "",
        "| Source | Closes | From | To | Evaluated (30d) |",
        "|---|---:|---|---|---:|",
    ]
    for source in sources:
        block = summary["sources"][source]
        evaluated = (block["horizons"].get("30") or {}).get("baseline") or {}
        lines.append(
            f"| {source} | {block['days']} | {block['from']} | {block['to']} "
            f"| {evaluated.get('days', 0)} |"
        )

    lines += [
        "",
        "## BUY edge versus all days",
        "",
        "Mean forward return of BUY days minus the all-days baseline, in",
        "percentage points. Negative means a BUY did worse than picking a day at",
        "random.",
        "",
        "| Source | " + " | ".join(f"{h}d" for h in horizons) + " |",
        "|---|" + "---:|" * len(horizons),
    ]
    for source in sources:
        cells = []
        for horizon in horizons:
            block = summary["sources"][source]["horizons"].get(str(horizon), {})
            buy = block.get("gated", {}).get("BUY")
            cells.append(_cell(buy["edge_mean_pct"] if buy else None))
        lines.append(f"| {source} | " + " | ".join(cells) + " |")

    no_buy = [
        source
        for source in sources
        if not (summary["sources"][source]["horizons"].get("30", {}).get("gated") or {}).get(
            "BUY"
        )
    ]
    lines += [""]
    if no_buy:
        lines += [
            f"`n/a` means the rule produced no BUY days for {', '.join(no_buy)} in the",
            "evaluable window, so there is nothing to score.",
        ]
    else:
        lines += ["Every source produced at least one BUY day in the evaluable window."]

    lines += [
        "",
        "## Downside, 30-day forward",
        "",
        f"Share of windows worse than {summary['tail_threshold_pct']:g}%.",
        "",
        "| Source | Baseline | BUY gated | BUY ungated | p10 gated | p10 ungated |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for source in sources:
        block = summary["sources"][source]["horizons"].get("30", {})
        baseline = block.get("baseline") or {}
        gated = (block.get("gated") or {}).get("BUY") or {}
        ungated = (block.get("ungated") or {}).get("BUY") or {}
        lines.append(
            f"| {source} | {_cell(baseline.get('tail_loss_rate'), '%')} "
            f"| {_cell(gated.get('tail_loss_rate'), '%')} "
            f"| {_cell(ungated.get('tail_loss_rate'), '%')} "
            f"| {_cell(gated.get('p10'), '%')} "
            f"| {_cell(ungated.get('p10'), '%')} |"
        )

    lines += [
        "",
        "## What following each label costs (30-day)",
        "",
        "Edge is the label's mean minus the all-days baseline. Episodes are runs",
        "of the same label; the day count overstates independent samples when a",
        "label persists.",
        "",
        "| Source | Label | Days | Episodes | Up-rate | Median | Mean | Edge | Mean 95% CI |",
        "|---|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for source in sources:
        block = summary["sources"][source]["horizons"].get("30", {})
        for label in LABELS:
            stats = (block.get("gated") or {}).get(label)
            if not stats:
                continue
            ci = stats.get("mean_ci")
            ci_text = f"{ci[0]} .. {ci[1]}" if ci else "n/a"
            lines.append(
                f"| {source} | {label} | {stats['days']} | {stats['episodes']} "
                f"| {stats['up_rate']}% | {stats['median']}% | {stats['mean']}% "
                f"| {stats['edge_mean_pct']} | {ci_text} |"
            )

    lines += [
        "",
        "## How to read this",
        "",
        "- These are Indodax closes: the market the app actually trades. The",
        "  Binance/PAXG tables in `signal-research.md` cover a longer history and",
        "  are a cross-check, not a reproduction target.",
        "- A label is scored on its own terms. BUY is judged on forward return",
        "  after cost and on tail risk; SELL is judged on the return it gave up;",
        "  WAIT is a default, so it should track the baseline.",
        "- The backtest is in-sample: the thresholds were chosen on this history.",
        "  Only forward-recorded signals can show whether the deployed rule holds.",
    ]
    thin = [
        source
        for source in sources
        if (
            (
                (summary["sources"][source]["horizons"].get("30") or {}).get("baseline")
                or {}
            ).get("days")
            or 0
        )
        < 200
    ]
    if thin:
        lines += [
            f"- {', '.join(thin)} has fewer than 200 evaluable days. Its rows are",
            "  context, not evidence; the long-history gold cross-check stays the",
            "  PAXG run in `signal-research.md`.",
        ]
    lines += [
        "- None of this is advice. It is a base rate next to a label.",
        "",
    ]
    return "\n".join(lines)


def _write_text(path: Path, text: str) -> None:
    """Always LF, so the committed file does not depend on the OS that wrote it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def write_expected(summary: dict, path: Path = DEFAULT_EXPECTED) -> None:
    _write_text(path, json.dumps(summary, indent=2, sort_keys=True) + "\n")


EVIDENCE_ARTIFACT = SERVICE_DIR / "app" / "evidence.json"
EVIDENCE_HORIZON = 30


def build_evidence(summary: dict) -> dict:
    """The slice of the report the API serves next to a signal. Same frozen
    numbers, trimmed to one horizon and to the deployed (gated) labels."""
    hblock = None
    artifact = {
        "generated_from": {
            "fixture_sha256": summary["fixture_sha256"],
            "cost_bps": summary["cost_bps"],
            "horizon_days": EVIDENCE_HORIZON,
        },
        "sources": {},
    }
    for source, block in summary["sources"].items():
        hblock = block["horizons"].get(str(EVIDENCE_HORIZON))
        if not hblock or not hblock.get("baseline"):
            continue
        baseline = hblock["baseline"]
        artifact["sources"][source] = {
            "window": {
                "from": block["from"],
                "to": block["to"],
                "samples": baseline["days"],
            },
            "baseline": {
                key: baseline[key]
                for key in ("up_rate", "median", "mean", "tail_loss_rate")
            },
            "signals": {
                label: {
                    key: stats[key]
                    for key in (
                        "days",
                        "episodes",
                        "up_rate",
                        "median",
                        "mean",
                        "tail_loss_rate",
                        "edge_mean_pct",
                        "edge_up_rate_pp",
                        "mean_ci",
                    )
                }
                for label, stats in (hblock.get("gated") or {}).items()
            },
        }
    return artifact


def write_evidence(summary: dict, path: Path = EVIDENCE_ARTIFACT) -> None:
    _write_text(path, json.dumps(build_evidence(summary), indent=2, sort_keys=True) + "\n")


def _parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    parser.add_argument("--sources", nargs="+", default=list(BACKTEST_SOURCES))
    parser.add_argument("--horizons", nargs="+", type=int, default=list(HORIZONS))
    parser.add_argument("--cost-bps", type=float, default=COST_BPS)
    parser.add_argument(
        "--write-expected",
        action="store_true",
        help=f"refreeze {DEFAULT_EXPECTED.relative_to(DEFAULT_EXPECTED.parents[2])}",
    )
    parser.add_argument(
        "--write-doc",
        nargs="?",
        const=DEFAULT_DOC,
        type=Path,
        default=None,
        help="write the generated report (default docs/signal-validation-report.md)",
    )
    parser.add_argument("--json", action="store_true", help="print JSON, not the report")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = _parse_args(argv)
    df = load_fixture(args.fixture)
    missing = [s for s in args.sources if s not in set(df["source"])]
    if missing:
        print(f"Fixture has no rows for: {', '.join(missing)}")
        return 2

    frames = [
        replay(df, source, tuple(args.horizons), args.cost_bps).assign(source=source)
        for source in args.sources
    ]
    replay_df = pd.concat(frames, ignore_index=True)
    summary = summarise(
        df,
        replay_df,
        tuple(args.sources),
        tuple(args.horizons),
        args.cost_bps,
        fixture_sha256(args.fixture),
    )

    if args.write_expected:
        write_expected(summary)
        write_evidence(summary)
        print(f"Wrote {DEFAULT_EXPECTED}")
        print(f"Wrote {EVIDENCE_ARTIFACT}")
    if args.write_doc:
        _write_text(args.write_doc, render_report(summary))
        print(f"Wrote {args.write_doc}")

    print(json.dumps(summary, indent=2, sort_keys=True) if args.json else render_report(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
