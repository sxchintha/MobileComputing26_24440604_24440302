"""The per-condition summary of the unlock rows."""

import csv
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "experiments" / "scripts"))
import exp1_summary as summary  # noqa: E402
import exp1_trial as trial  # noqa: E402


def row(variant: str, status: str, ack: str = "ok", seconds: str = "", ghost: bool = False) -> dict[str, str]:
    values = dict.fromkeys(trial.FIELDS, "")
    values |= {"variant": variant, "profile": "lossy", "ttl_s": "30", "ride_status": status, "ack_status": ack}
    return values | {"ack_s": seconds, "open_s": seconds, "ghost": str(ghost)}


def test_percentiles_interpolate():
    assert summary.percentile([4, 1, 3, 2], 0.5) == 2.5
    assert summary.percentile([7], 0.95) == 7


def test_wilson_interval():
    assert summary.wilson(90, 100) == pytest.approx((0.8256, 0.9448), abs=1e-4)
    assert summary.wilson(20, 20)[1] == 1


def test_one_row_per_condition_with_times_of_successful_unlocks():
    rows = [row("poll-5s", "active", seconds=str(s)) for s in (1, 2, 3)]
    rows += [
        row("poll-5s", "failed", ack="expired", seconds="40"),
        row("poll-5s", "failed", ack="", ghost=False),
        row("poll-5s", "failed", ack="ok", seconds="50", ghost=True),
        row("longpoll", "failed", ack="bad_sig"),
    ]

    polled, held = summary.summarize(rows)

    assert (polled["variant"], polled["runs"], polled["succeeded"], polled["success_rate"]) == ("poll-5s", 6, 3, 0.5)
    assert (polled["ghosts"], polled["expired"], polled["unanswered"], polled["rejected"]) == (1, 1, 1, 0)
    assert polled["ack_median_s"] == 2 and 1 <= polled["ack_median_low"] <= polled["ack_median_high"] <= 3
    assert (held["rejected"], held["ack_median_s"]) == (1, "")


def test_the_summary_is_written_as_csv(tmp_path, monkeypatch):
    rows, out = tmp_path / "unlocks.csv", tmp_path / "summary.csv"
    with rows.open("w", newline="") as file:
        writer = csv.DictWriter(file, trial.FIELDS)
        writer.writeheader()
        writer.writerow(row("longpoll", "active", seconds="0.4"))
    monkeypatch.setattr(sys, "argv", ["exp1_summary", str(rows), "--out", str(out)])

    summary.main()

    with out.open(newline="") as file:
        [written] = csv.DictReader(file)
    assert (written["variant"], written["success_rate"], written["ack_p95_s"]) == ("longpoll", "1.0", "0.4")
