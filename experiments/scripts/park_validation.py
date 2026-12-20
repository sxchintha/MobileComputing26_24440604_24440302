"""Park validation: how often GPS drift makes the radius check give the wrong answer.

    cd backend && PYTHONPATH=. uv run python ../experiments/scripts/park_validation.py

Replays the committed Experiment 2 scenarios in which the bike stands still. Their GPS noise is measured
drift from real phones (Zenodo 1312834), placed around a known parking position. Every fix is treated as
one park attempt, checked with the backend's own distance function.

Writes to experiments/results/park_validation/:
- false_rejections.csv: correct parks refused as "too far", per radius, for all sessions and for each phone.
- false_acceptances.csv: parks accepted although the bike really stands some distance from the spot.
"""

import csv
import json
import math
import random
from collections import defaultdict
from pathlib import Path

from app.park import distance_m

ROOT = Path(__file__).resolve().parents[2]
SCENARIOS = ROOT / "experiments" / "data" / "exp2" / "scenarios"
RESULTS = ROOT / "experiments" / "results" / "park_validation"

# The other kinds move the bike or add synthetic GPS jumps.
STILL_KINDS = {"drift_only", "knock", "wind", "boundary_parked"}
RADII_M = (5, 10, 15, 20, 25, 30)
RETRY_S = 60
WRONG_BY_M = (20, 30, 50, 100)  # the seeded spots are about 100 m apart
BEARINGS = 8
RESAMPLES = 2000
METERS_PER_DEGREE = 111_320.0

Point = tuple[float, float]


def move(point: Point, east_m: float, north_m: float) -> Point:
    lat, lon = point
    return (lat + north_m / METERS_PER_DEGREE,
            lon + east_m / (METERS_PER_DEGREE * math.cos(math.radians(lat))))


def read_windows() -> dict[str, list[tuple[Point, list[Point]]]]:
    """The true spot and the reported fixes of each still window, by phone session."""
    home = tuple(json.loads((SCENARIOS / "area.json").read_text())["home"])
    sessions = defaultdict(list)
    with open(SCENARIOS / "index.csv", newline="") as f:
        for row in csv.DictReader(f):
            if row["kind"] not in STILL_KINDS:
                continue
            with open(SCENARIOS / f"{row['id']}.csv", newline="") as scenario:
                fixes = [(float(r["lat"]), float(r["lon"])) for r in csv.DictReader(scenario)]
            spot = move(home, float(row["anchor_east"]), 0)
            sessions[row["drift_source"].split("@")[0]].append((spot, fixes))
    return sessions


def session_interval(counts: list[tuple[int, int]]) -> tuple[float, float]:
    """95% bootstrap interval. Whole sessions are resampled, because fixes within one are not independent."""
    rng = random.Random(2026)
    rates = []
    for _ in range(RESAMPLES):
        sample = rng.choices(counts, k=len(counts))
        rates.append(sum(c[0] for c in sample) / sum(c[1] for c in sample))
    rates.sort()
    return rates[int(0.025 * RESAMPLES)], rates[int(0.975 * RESAMPLES) - 1]


def percent(part: int, whole: int) -> str:
    return f"{100 * part / whole:.2f}" if whole else ""


def false_rejections(sessions: dict[str, list[tuple[Point, list[Point]]]]) -> list[dict]:
    distances = {
        name: [[distance_m(*fix, *spot) for fix in fixes] for spot, fixes in windows]
        for name, windows in sessions.items()
    }
    phones = defaultdict(list)
    for name in sorted(distances):
        phones[name.rsplit("_", 1)[0]].append(name)
    rows = []
    for radius in RADII_M:
        for phone, names in [("all", sorted(distances)), *phones.items()]:
            windows = [window for name in names for window in distances[name]]
            attempts = sum(map(len, windows))
            refused = sum(d > radius for window in windows for d in window)
            retries = [window[i + RETRY_S] > radius
                       for window in windows for i, d in enumerate(window[:-RETRY_S]) if d > radius]
            low, high = "", ""
            if phone == "all":
                counts = [(sum(d > radius for w in distances[n] for d in w), sum(map(len, distances[n]))) for n in names]
                low, high = (f"{100 * bound:.2f}" for bound in session_interval(counts))
            rows.append({"radius_m": radius, "phone": phone, "windows": len(windows), "attempts": attempts,
                         "refused": refused, "refused_pct": percent(refused, attempts), "ci_low_pct": low,
                         "ci_high_pct": high, f"still_refused_after_{RETRY_S}s_pct": percent(sum(retries), len(retries))})
    return rows


def false_acceptances(sessions: dict[str, list[tuple[Point, list[Point]]]]) -> list[dict]:
    rows = []
    for wrong_by in WRONG_BY_M:
        angles = [2 * math.pi * i / BEARINGS for i in range(BEARINGS)]
        distances = []
        for windows in sessions.values():
            for bike, fixes in windows:
                spots = [move(bike, wrong_by * math.cos(a), wrong_by * math.sin(a)) for a in angles]
                distances += [distance_m(*fix, *spot) for fix in fixes for spot in spots]
        for radius in RADII_M:
            accepted = sum(d <= radius for d in distances)
            rows.append({"radius_m": radius, "bike_to_spot_m": wrong_by, "attempts": len(distances),
                         "accepted": accepted, "accepted_pct": percent(accepted, len(distances))})
    return rows


def write(name: str, rows: list[dict]) -> None:
    with open(RESULTS / name, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    sessions = read_windows()
    RESULTS.mkdir(parents=True, exist_ok=True)
    rejections, acceptances = false_rejections(sessions), false_acceptances(sessions)
    write("false_rejections.csv", rejections)
    write("false_acceptances.csv", acceptances)

    print(f"{sum(map(len, sessions.values()))} still windows from {len(sessions)} phone sessions")
    for row in rejections:
        if row["phone"] == "all":
            print(f"radius {row['radius_m']:>2} m: {row['refused_pct']}% of correct parks refused "
                  f"(95% CI {row['ci_low_pct']}-{row['ci_high_pct']}%)")


if __name__ == "__main__":
    main()
