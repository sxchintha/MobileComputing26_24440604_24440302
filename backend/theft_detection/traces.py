"""Replay built-in synthetic traces through both rules and print what the detector decides.

Run from backend/:  uv run python -m theft_detection.traces
"""

import math
import random
from collections.abc import Iterator

from theft_detection.detector import ActionKind, Config, Rule, Sample, State, step
from theft_detection.geo import Point
from theft_detection.rules import AccelWindow, Fix

HOME: Point = (6.9271, 79.8612)  # a parking spot in Colombo
QUIET_STD = 0.05  # m/s², a parked bike
CARRY_STD = 2.5  # m/s², a bike being wheeled or carried


def offset(origin: Point, east_m: float, north_m: float) -> Point:
    lat = origin[0] + north_m / 111_320.0
    lon = origin[1] + east_m / (111_320.0 * math.cos(math.radians(origin[0])))
    return (lat, lon)


def trace(
    seconds: int,
    *,
    seed: int,
    drift_m: float = 3.0,
    position=lambda t: (0.0, 0.0),
    accel=lambda t: QUIET_STD,
    gps: bool = True,
) -> Iterator[Sample]:
    """One fix per second and one accelerometer window every 2 s.

    position(t) gives the true (east, north) offset from HOME in metres; GPS adds Gaussian drift.
    accel(t) gives the window's spread of |a| − g.
    """
    rng = random.Random(seed)
    for t in range(seconds):
        fix = None
        if gps:
            east, north = position(t)
            lat, lon = offset(HOME, east + rng.gauss(0, drift_m), north + rng.gauss(0, drift_m))
            fix = Fix(float(t), lat, lon)
        window = AccelWindow(float(t), abs(accel(t) + rng.gauss(0, 0.03))) if t % 2 == 0 else None
        yield Sample(fix=fix, accel=window)


def drift_only() -> Iterator[Sample]:
    return trace(600, seed=1)


def theft() -> Iterator[Sample]:
    start = 30  # thief starts wheeling the bike away at walking pace

    def position(t: int) -> tuple[float, float]:
        return (max(0, t - start) * 1.3, 0.0)

    return trace(180, seed=2, position=position, accel=lambda t: CARRY_STD if t >= start else QUIET_STD)


def multipath_jump() -> Iterator[Sample]:
    """Parked and still, but GPS jumps ~35 m for 8 s (reflections off a building)."""
    return trace(300, seed=3, position=lambda t: (35.0, 0.0) if 100 <= t < 108 else (0.0, 0.0))


def knock() -> Iterator[Sample]:
    """Someone bumps the bike: 4 s of shaking, no movement."""
    return trace(300, seed=4, accel=lambda t: 3.0 if 60 <= t < 64 else QUIET_STD)


def wind() -> Iterator[Sample]:
    """Wind rattles the bike: steady low-level vibration."""
    return trace(300, seed=5, accel=lambda t: 0.4)


TRACES = {
    "theft": (theft, True),
    "drift only": (drift_only, False),
    "multipath jump": (multipath_jump, False),
    "knock": (knock, False),
    "wind": (wind, False),
}


def run(samples: Iterator[Sample], cfg: Config) -> list:
    state, out = State(), []
    for sample in samples:
        state, actions = step(state, sample, cfg)
        out.extend(actions)
    return out


def main() -> None:
    print(f"{'trace':<16}{'theft?':<8}{'rule':<10}{'decision':<10}{'chirps':<8}{'theft at':<10}result")
    for name, (make, is_theft) in TRACES.items():
        for rule in (Rule.GPS_ONLY, Rule.FUSION):
            actions = run(make(), Config(rule=rule))
            chirps = sum(a.kind == ActionKind.CHIRP for a in actions)
            thefts = [a for a in actions if a.kind == ActionKind.THEFT]
            decided = bool(thefts)
            at = f"{thefts[0].t:.0f} s" if thefts else "-"
            if decided == is_theft:
                result = "correct"
            else:
                result = "FALSE ALARM" if decided else "MISSED"
            verdict = "theft" if decided else "none"
            print(f"{name:<16}{'yes' if is_theft else 'no':<8}{rule:<10}{verdict:<10}{chirps:<8}{at:<10}{result}")


if __name__ == "__main__":
    main()
