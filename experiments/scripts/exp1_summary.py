"""One row per condition from the runner's unlock rows, for a spreadsheet or plots.

    cd backend && uv run python ../experiments/scripts/exp1_summary.py ../experiments/data/exp1/unlocks.csv

Success rates have 95% Wilson intervals; median and 95th percentile times have 95% bootstrap
intervals. Times are of successful unlocks only, from the rider's request.
"""

import argparse
import csv
import math
import random
from collections.abc import Callable
from pathlib import Path

DEFAULT_OUT = Path(__file__).resolve().parents[1] / "results" / "exp1" / "summary.csv"
Z = 1.96  # for 95% intervals
RESAMPLES = 2000

Row = dict[str, str]
Value = str | int | float


def percentile(values: list[float], fraction: float) -> float:
    """Linear interpolation between the two nearest values."""
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    below = math.floor(position)
    above = min(below + 1, len(ordered) - 1)
    return ordered[below] + (ordered[above] - ordered[below]) * (position - below)


def wilson(successes: int, runs: int) -> tuple[float, float]:
    p = successes / runs
    scale = 1 + Z**2 / runs
    center = (p + Z**2 / (2 * runs)) / scale
    half = Z * math.sqrt(p * (1 - p) / runs + Z**2 / (4 * runs**2)) / scale
    return max(0.0, center - half), min(1.0, center + half)


def bootstrap(values: list[float], statistic: Callable[[list[float]], float]) -> tuple[float, float]:
    # A fixed seed, so that the same rows always give the same table.
    rng = random.Random(0)
    estimates = [statistic(rng.choices(values, k=len(values))) for _ in range(RESAMPLES)]
    return percentile(estimates, 0.025), percentile(estimates, 0.975)


def times(rows: list[Row], column: str) -> list[float]:
    return [float(row[column]) for row in rows if row["ride_status"] == "active" and row[column]]


def condition_summary(rows: list[Row]) -> dict[str, Value]:
    first = rows[0]
    runs = len(rows)
    succeeded = sum(row["ride_status"] == "active" for row in rows)
    low, high = wilson(succeeded, runs)
    answers = [row["ack_status"] for row in rows]
    summary: dict[str, Value] = {
        "variant": first["variant"],
        "profile": first["profile"],
        "ttl_s": int(first["ttl_s"]),
        "runs": runs,
        "succeeded": succeeded,
        "success_rate": round(succeeded / runs, 4),
        "success_low": round(low, 4),
        "success_high": round(high, 4),
        "ghosts": sum(row["ghost"] == "True" for row in rows),
        "expired": answers.count("expired"),
        "rejected": sum(answer not in ("", "ok", "duplicate", "expired") for answer in answers),
        "unanswered": answers.count(""),
    }
    for name, column in (("ack", "ack_s"), ("open", "open_s")):
        values = times(rows, column)
        for label, fraction in (("median", 0.5), ("p95", 0.95)):
            key = f"{name}_{label}"
            if not values:
                summary |= {f"{key}_s": "", f"{key}_low": "", f"{key}_high": ""}
                continue
            low, high = bootstrap(values, lambda sample: percentile(sample, fraction))
            summary[f"{key}_s"] = round(percentile(values, fraction), 3)
            summary[f"{key}_low"] = round(low, 3)
            summary[f"{key}_high"] = round(high, 3)
    return summary


def summarize(rows: list[Row]) -> list[dict[str, Value]]:
    """Conditions in the order they first appear, which is the order they were run."""
    conditions: dict[tuple[str, str, str], list[Row]] = {}
    for row in rows:
        conditions.setdefault((row["variant"], row["profile"], row["ttl_s"]), []).append(row)
    return [condition_summary(group) for group in conditions.values()]


def main() -> None:
    parser = argparse.ArgumentParser(description="Summarize Experiment 1's unlocks, one row per condition.")
    parser.add_argument("rows", type=Path, help="the runner's CSV of unlocks")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help=f"summary CSV (default {DEFAULT_OUT})")
    args = parser.parse_args()
    if not args.rows.exists():
        raise SystemExit(f"{args.rows} not found")
    with args.rows.open(newline="") as file:
        summaries = summarize(list(csv.DictReader(file)))
    if not summaries:
        raise SystemExit(f"no runs in {args.rows}")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", newline="") as file:
        writer = csv.DictWriter(file, list(summaries[0]))
        writer.writeheader()
        writer.writerows(summaries)
    print(f"Wrote {len(summaries)} conditions to {args.out}")


if __name__ == "__main__":
    main()
