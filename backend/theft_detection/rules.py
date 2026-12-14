"""Sensor inputs and the per-sample tests the detector combines."""

import math
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from theft_detection.geo import Point, Polygon, haversine_m, signed_boundary_distance_m

GRAVITY = 9.80665


@dataclass(frozen=True)
class Fix:
    t: float  # seconds
    lat: float
    lon: float
    speed_mps: float | None = None  # from the receiver; estimated from the previous fix when missing

    @property
    def point(self) -> Point:
        return (self.lat, self.lon)


@dataclass(frozen=True)
class AccelWindow:
    """One window of accelerometer readings, reduced to the spread of |a| around gravity."""

    t: float  # end of the window, seconds
    std: float  # m/s²


def accel_windows(readings: Iterable[tuple[float, float, float, float]], window_s: float = 2.0) -> Iterator[AccelWindow]:
    """Group (t, ax, ay, az) readings into fixed windows of window_s seconds."""
    start: float | None = None
    values: list[float] = []
    for t, ax, ay, az in readings:
        if start is None:
            start = t
        if t - start >= window_s and values:
            yield AccelWindow(start + window_s, _std(values))
            start, values = t, []
        values.append(math.sqrt(ax * ax + ay * ay + az * az) - GRAVITY)
    if start is not None and values:
        yield AccelWindow(start + window_s, _std(values))


def _std(values: list[float]) -> float:
    mean = sum(values) / len(values)
    return math.sqrt(sum((v - mean) ** 2 for v in values) / len(values))


def is_moving(window: AccelWindow, threshold: float) -> bool:
    return window.std >= threshold


def distance_m(a: Point, b: Point) -> float:
    return haversine_m(a, b)


def speed_mps(fix: Fix, previous: Fix | None) -> float | None:
    if fix.speed_mps is not None:
        return fix.speed_mps
    if previous is None or fix.t <= previous.t:
        return None
    return haversine_m(previous.point, fix.point) / (fix.t - previous.t)


def outside_by_m(fix: Fix, area: Polygon) -> float:
    """How far outside the service area the fix is; negative when inside."""
    return signed_boundary_distance_m(fix.point, area)
