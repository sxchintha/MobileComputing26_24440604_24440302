"""Distances and polygon tests on latitude/longitude points, accurate enough at city scale."""

import math

EARTH_RADIUS_M = 6_371_000.0

Point = tuple[float, float]  # (lat, lon) in degrees
Polygon = list[Point]


def haversine_m(a: Point, b: Point) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(h))


def _local_xy(p: Point, origin: Point) -> tuple[float, float]:
    """Metres east and north of origin (equirectangular projection)."""
    x = math.radians(p[1] - origin[1]) * EARTH_RADIUS_M * math.cos(math.radians(origin[0]))
    y = math.radians(p[0] - origin[0]) * EARTH_RADIUS_M
    return x, y


def point_in_polygon(p: Point, polygon: Polygon) -> bool:
    inside = False
    lat, lon = p
    for (lat1, lon1), (lat2, lon2) in zip(polygon, polygon[1:] + polygon[:1]):
        if (lat1 > lat) != (lat2 > lat):
            crossing_lon = lon1 + (lat - lat1) * (lon2 - lon1) / (lat2 - lat1)
            if lon < crossing_lon:
                inside = not inside
    return inside


def distance_to_boundary_m(p: Point, polygon: Polygon) -> float:
    best = math.inf
    for a, b in zip(polygon, polygon[1:] + polygon[:1]):
        ax, ay = _local_xy(a, p)
        bx, by = _local_xy(b, p)
        dx, dy = bx - ax, by - ay
        length_sq = dx * dx + dy * dy
        t = 0.0 if length_sq == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / length_sq))
        best = min(best, math.hypot(ax + t * dx, ay + t * dy))
    return best


def signed_boundary_distance_m(p: Point, polygon: Polygon) -> float:
    """Distance to the boundary: negative inside the polygon, positive outside."""
    d = distance_to_boundary_m(p, polygon)
    return -d if point_in_polygon(p, polygon) else d
