"""Sensor replay: the bike's GPS receiver and accelerometer, fed from an Experiment 2 scenario file.

Scenarios are recorded around a fixed test position. Replay moves the whole trace so that its parked
position lands on this bike's own parking spot, keeping the drift, motion and timing as recorded.
"""

import csv
import json
import statistics
from dataclasses import dataclass
from pathlib import Path

from theft_detection.detector import Sample
from theft_detection.rules import AccelWindow, Fix

ANCHOR_FIXES = 10
# Short names for manual runs; any scenario id from index.csv also works.
ALIASES = {"theft": "theft_carry_001", "tow": "tow_out_001", "knock": "knock_001", "wind": "wind_001",
           "jump": "multipath_001", "drift": "drift_only_001", "ride_out": "ride_exit_001", "ride_in": "ride_inside_001"}


@dataclass(frozen=True)
class Scenario:
    id: str
    kind: str
    label: str
    theft_start: float | None
    samples: list[Sample]


def find(name: str, folder: Path) -> Path:
    path = folder / f"{ALIASES.get(name, name)}.csv"
    if not path.exists():
        raise SystemExit(f"no scenario {name!r} in {folder}")
    return path


def load(name: str, folder: Path, home: tuple[float, float], centre: tuple[float, float] | None = None) -> Scenario:
    """A scenario moved onto this bike. Parked scenarios start at `home`; ride scenarios keep their path relative
    to the test area they were composed in (area.json), centred on `centre`, the service area's middle."""
    path = find(name, folder)
    meta = {}
    index = folder / "index.csv"
    if index.exists():
        with open(index) as f:
            meta = next((row for row in csv.DictReader(f) if row["id"] == path.stem), {})
    rows = list(csv.DictReader(open(path)))
    first = rows[:ANCHOR_FIXES]
    area_file = folder / "area.json"
    if meta.get("kind", "").startswith("ride") and centre is not None and area_file.exists():
        origin = json.loads(area_file.read_text())["home"]
        shift_lat, shift_lon = centre[0] - origin[0], centre[1] - origin[1]
    else:
        shift_lat = home[0] - statistics.median(float(r["lat"]) for r in first)
        shift_lon = home[1] - statistics.median(float(r["lon"]) for r in first)
    samples = []
    for r in rows:
        t = float(r["t"])
        speed = float(r["speed_mps"]) if r["speed_mps"] else None
        fix = Fix(t, float(r["lat"]) + shift_lat, float(r["lon"]) + shift_lon, speed)
        accel = AccelWindow(t, float(r["accel_std"])) if r["accel_std"] else None
        samples.append(Sample(fix=fix, accel=accel))
    theft_start = float(meta["theft_start"]) if meta.get("theft_start") else None
    return Scenario(path.stem, meta.get("kind", ""), meta.get("label", ""), theft_start, samples)


def parked_at(home: tuple[float, float], t: float) -> Sample:
    """What a quiet, parked bike reports when no scenario is playing."""
    return Sample(fix=Fix(t, home[0], home[1], 0.0), accel=AccelWindow(t, 0.03) if int(t) % 2 == 0 else None)
