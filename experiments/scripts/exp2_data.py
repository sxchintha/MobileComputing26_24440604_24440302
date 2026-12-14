"""Experiment 2 data: download the public datasets, measure GPS drift, and compose labelled scenarios.

    cd backend && uv run --with pyproj python ../experiments/scripts/exp2_data.py

Sources (downloaded into experiments/data/exp2/raw/, which git ignores):
- GPS drift: stationary NMEA ($GPGGA, 1 Hz) from six Samsung Galaxy phones at a surveyed point,
  two sessions. Zenodo record 1312834, CC BY 4.0.
- Motion: WISDM Activity Recognition v1.1, phone accelerometer at 20 Hz. Walking is used as
  "bike being wheeled or carried away".
- Knocks, wind, GPS multipath jumps and vehicle vibration are synthetic. They are marked as such
  in the scenario index.

Writes:
- experiments/results/exp2/drift.csv: drift per phone and session, and all together.
- experiments/data/exp2/drift/<phone>_<session>.csv: drift tracks (east/north metres from the
  session's median position), the GPS replay library.
- experiments/data/exp2/scenarios/index.csv and one CSV per scenario (t, lat, lon, speed, accel_std).
"""

import argparse
import csv
import json
import math
import random
import ssl
import statistics
import sys
import tarfile
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from theft_detection.geo import haversine_m  # noqa: E402
from theft_detection.rules import GRAVITY  # noqa: E402

DATA = ROOT / "experiments" / "data" / "exp2"
RAW = DATA / "raw"
RESULTS = ROOT / "experiments" / "results" / "exp2"

ZENODO_RECORD = "https://zenodo.org/api/records/1312834"
WISDM_URL = "https://www.cis.fordham.edu/wisdm/includes/datasets/latest/WISDM_ar_latest.tar.gz"
REFERENCE_CRS = "EPSG:2177"  # Poland CS2000 zone 6, used by the dataset's Reference.txt

HOME = (6.9271, 79.8612)  # a parking spot in Colombo; scenarios are placed around it
AREA_HALF_M = 200.0  # test service area: a 400 m square centred on HOME
WISDM_HZ = 20
WINDOW_S = 2.0


# --- download -------------------------------------------------------------------------------------


def _tls_context() -> ssl.SSLContext:
    """Python from python.org on macOS has no CA bundle of its own; use certifi's (installed with httpx)."""
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


TLS = _tls_context()



def fetch(url: str, dest: Path, attempts: int = 2, limit_s: float = 180.0) -> Path | None:
    """Download once and cache. Returns None if the server is too slow (Zenodo sometimes throttles)."""
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    for attempt in range(1, attempts + 1):
        print(f"  downloading {dest.name}" + (f" (attempt {attempt})" if attempt > 1 else ""))
        deadline = time.monotonic() + limit_s
        try:
            with urllib.request.urlopen(url, timeout=30, context=TLS) as response, open(tmp, "wb") as out:
                while chunk := response.read(1 << 16):
                    out.write(chunk)
                    if time.monotonic() > deadline:
                        raise TimeoutError(f"slower than {limit_s:.0f} s")
            tmp.rename(dest)
            return dest
        except OSError as error:  # timeouts and dropped connections
            print(f"    failed: {error}")
    tmp.unlink(missing_ok=True)
    return None


def download() -> tuple[list[Path], Path, Path]:
    gnss_dir = RAW / "gnss"
    with urllib.request.urlopen(ZENODO_RECORD, timeout=60, context=TLS) as response:
        record = json.load(response)
    paths = []
    for f in record["files"]:
        name = f["key"]
        if not (name.endswith(".csv") or name == "Reference.txt"):
            continue
        url = f["links"]["self"]
        assert urllib.parse.urlparse(url).hostname == "zenodo.org"
        path = fetch(url, gnss_dir / name.replace(" ", "_"))
        if path is None:
            print(f"    skipped {name}: run again later to include it")
        else:
            paths.append(path)
    reference = gnss_dir / "Reference.txt"
    archive = fetch(WISDM_URL, RAW / "wisdm" / "WISDM_ar_latest.tar.gz", limit_s=600)
    if archive is None or not reference.exists():
        raise SystemExit("WISDM or Reference.txt did not download; run again")
    wisdm = RAW / "wisdm" / "WISDM_ar_v1.1" / "WISDM_ar_v1.1_raw.txt"
    if not wisdm.exists():
        with tarfile.open(archive) as tar:
            tar.extractall(archive.parent, filter="data")
    return sorted(p for p in paths if p.suffix == ".csv"), reference, wisdm


# --- GPS drift ------------------------------------------------------------------------------------

PHONE_CODES = {"S3_mini": "S3mini", "S4": "S4", "S5": "S5", "S6": "S6", "S7": "S7", "Young": "Y"}


@dataclass
class DriftTrack:
    phone: str
    session: str
    east: list[float]  # metres from the session's median position, one per second
    north: list[float]
    error_to_reference: list[float]


def _nmea_degrees(value: str, hemisphere: str, degree_digits: int) -> float:
    degrees = int(value[:degree_digits]) + float(value[degree_digits:]) / 60.0
    return -degrees if hemisphere in ("S", "W") else degrees


def read_gpgga(path: Path) -> list[tuple[float, float]]:
    fixes = []
    for line in path.read_text(errors="replace").splitlines():
        f = line.strip().split(";")
        if len(f) < 7 or f[0] != "$GPGGA" or not f[2] or not f[4] or f[6] in ("", "0"):
            continue
        try:
            fixes.append((_nmea_degrees(f[2], f[3], 2), _nmea_degrees(f[4], f[5], 3)))
        except ValueError:
            continue
    return fixes


def read_reference(path: Path) -> dict[str, tuple[float, float]]:
    from pyproj import Transformer

    to_wgs84 = Transformer.from_crs(REFERENCE_CRS, "EPSG:4326", always_xy=True)
    out = {}
    for line in path.read_text().splitlines():
        parts = line.split()
        if len(parts) >= 3:
            lon, lat = to_wgs84.transform(float(parts[1]), float(parts[2]))
            out[parts[0]] = (lat, lon)
    return out


def drift_tracks(paths: list[Path], reference: dict[str, tuple[float, float]]) -> list[DriftTrack]:
    tracks = []
    for path in paths:
        session, phone = path.stem.split("_Samsung_Galaxy_")
        fixes = read_gpgga(path)
        median = (statistics.median(p[0] for p in fixes), statistics.median(p[1] for p in fixes))
        cos_lat = math.cos(math.radians(median[0]))
        east = [(lon - median[1]) * 111_320.0 * cos_lat for _, lon in fixes]
        north = [(lat - median[0]) * 111_320.0 for lat, _ in fixes]
        ref = reference[PHONE_CODES[phone]]
        to_ref = [haversine_m(ref, p) for p in fixes]
        tracks.append(DriftTrack(phone, session, east, north, to_ref))
    return tracks


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    below = math.floor(position)
    above = min(below + 1, len(ordered) - 1)
    return ordered[below] + (ordered[above] - ordered[below]) * (position - below)


def drift_row(name: str, session: str, radius: list[float], to_ref: list[float]) -> dict:
    return {
        "phone": name,
        "session": session,
        "fixes": len(radius),
        "hours": round(len(radius) / 3600, 2),
        "p50_m": round(percentile(radius, 0.50), 2),
        "p95_m": round(percentile(radius, 0.95), 2),
        "p99_m": round(percentile(radius, 0.99), 2),
        "max_m": round(max(radius), 2),
        "ref_p50_m": round(percentile(to_ref, 0.50), 2),
        "ref_p95_m": round(percentile(to_ref, 0.95), 2),
    }


def write_drift(tracks: list[DriftTrack]) -> dict:
    RESULTS.mkdir(parents=True, exist_ok=True)
    (DATA / "drift").mkdir(parents=True, exist_ok=True)
    rows, all_radius, all_ref = [], [], []
    for tr in tracks:
        radius = [math.hypot(e, n) for e, n in zip(tr.east, tr.north, strict=True)]
        all_radius += radius
        all_ref += tr.error_to_reference
        rows.append(drift_row(tr.phone, tr.session, radius, tr.error_to_reference))
        with open(DATA / "drift" / f"{tr.phone}_{tr.session}.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["t", "east_m", "north_m"])
            for t, (e, n) in enumerate(zip(tr.east, tr.north, strict=True)):
                w.writerow([t, f"{e:.2f}", f"{n:.2f}"])
    total = drift_row("all", "all", all_radius, all_ref)
    rows.append(total)
    with open(RESULTS / "drift.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    return total


# --- WISDM walking --------------------------------------------------------------------------------


def walking_windows(path: Path, min_s: float = 120.0) -> list[list[float]]:
    """Runs of walking per user, each reduced to the spread of |a| − g per 2 s window."""
    per_window = int(WINDOW_S * WISDM_HZ)
    runs: list[list[float]] = []
    current: list[float] = []
    last_key = None
    for line in path.read_text(errors="replace").splitlines():
        for record in line.split(";"):
            f = record.strip().split(",")
            if len(f) != 6:
                continue
            try:
                key = (f[0], f[1])
                ax, ay, az = float(f[3]), float(f[4]), float(f[5])
            except ValueError:
                continue
            if key != last_key:
                if last_key is not None and last_key[1] == "Walking":
                    runs.append(current)
                current, last_key = [], key
            current.append(math.sqrt(ax * ax + ay * ay + az * az) - GRAVITY)
    if last_key is not None and last_key[1] == "Walking":
        runs.append(current)
    out = []
    for run in runs:
        if len(run) < min_s * WISDM_HZ:
            continue
        windows = [statistics.pstdev(run[i : i + per_window]) for i in range(0, len(run) - per_window + 1, per_window)]
        out.append(windows)
    return out


# --- scenarios ------------------------------------------------------------------------------------


def offset(east_m: float, north_m: float) -> tuple[float, float]:
    lat = HOME[0] + north_m / 111_320.0
    lon = HOME[1] + east_m / (111_320.0 * math.cos(math.radians(HOME[0])))
    return lat, lon


AREA = [offset(-AREA_HALF_M, -AREA_HALF_M), offset(AREA_HALF_M, -AREA_HALF_M), offset(AREA_HALF_M, AREA_HALF_M), offset(-AREA_HALF_M, AREA_HALF_M)]


class Composer:
    def __init__(self, tracks: list[DriftTrack], walks: list[list[float]], seed: int):
        self.rng = random.Random(seed)
        self.tracks = tracks
        self.walks = walks

    def drift(self, seconds: int) -> tuple[str, list[tuple[float, float]]]:
        track = self.rng.choice(self.tracks)
        start = self.rng.randrange(0, len(track.east) - seconds)
        name = f"{track.phone}_{track.session}@{start}"
        return name, list(zip(track.east[start : start + seconds], track.north[start : start + seconds], strict=True))

    def walk(self, windows: int) -> list[float]:
        walk = self.rng.choice([w for w in self.walks if len(w) >= windows] or self.walks)
        start = self.rng.randrange(0, max(1, len(walk) - windows))
        out = walk[start : start + windows]
        while len(out) < windows:
            out += walk[: windows - len(out)]
        return out

    def quiet(self) -> float:
        return abs(self.rng.gauss(0.03, 0.015))


def build(
    seconds: int,
    drift: list[tuple[float, float]],
    path,  # t -> (east, north, speed) true position
    accel,  # t (even) -> std
) -> list[tuple]:
    rows = []
    for t in range(seconds):
        east, north, speed = path(t)
        lat, lon = offset(east + drift[t][0], north + drift[t][1])
        std = accel(t) if t % 2 == 0 else None
        rows.append((t, f"{lat:.7f}", f"{lon:.7f}", "" if speed is None else f"{speed:.2f}", "" if std is None else f"{std:.3f}"))
    return rows


def compose(c: Composer, counts: dict[str, int]) -> list[tuple[dict, list[tuple]]]:
    rng = c.rng
    out = []

    def add(kind, label, rows, synthetic, drift_src, **extra):
        meta = {"id": f"{kind}_{sum(1 for m, _ in out if m['kind'] == kind) + 1:03d}", "kind": kind, "label": label,
                "seconds": len(rows), "synthetic": synthetic, "drift_source": drift_src}
        meta.update(extra)
        out.append((meta, rows))

    parked_s = 600
    still = lambda t: (0.0, 0.0, None)  # noqa: E731

    for _ in range(counts["drift_only"]):
        name, d = c.drift(parked_s)
        add("drift_only", "benign", build(parked_s, d, still, lambda t: c.quiet()), "no", name, anchor_east=0)

    for _ in range(counts["theft_carry"]):
        s = 300
        t0 = rng.randint(60, 120)
        speed = rng.uniform(0.8, 1.5)
        heading = rng.uniform(0, 2 * math.pi)
        walk = c.walk(s // 2)
        name, d = c.drift(s)

        def path(t, t0=t0, v=speed, h=heading):
            dist = max(0, t - t0) * v
            return (dist * math.cos(h), dist * math.sin(h), None)

        rows = build(s, d, path, lambda t, t0=t0, w=walk: w[t // 2] if t >= t0 else c.quiet())
        add("theft_carry", "theft", rows, "motion: WISDM walking", name, theft_start=t0, anchor_east=0)

    for _ in range(counts["jostle"]):
        t0 = rng.randint(100, 400)
        dur = rng.randint(5, 15)
        moved = rng.uniform(2, 5)
        walk = c.walk(dur // 2 + 1)
        name, d = c.drift(parked_s)

        def path(t, t0=t0, dur=dur, m=moved):
            return (min(max(0, t - t0) / dur, 1.0) * m, 0.0, None)

        rows = build(parked_s, d, path, lambda t, t0=t0, dur=dur, w=walk: w[(t - t0) // 2] if t0 <= t < t0 + dur else c.quiet())
        add("jostle", "benign", rows, "motion: WISDM walking", name, anchor_east=0, event_start=t0)

    for _ in range(counts["knock"]):
        knocks = [(rng.randint(30, 560), rng.randint(1, 4), rng.uniform(2.0, 5.0)) for _ in range(rng.randint(1, 3))]
        name, d = c.drift(parked_s)

        def accel(t, k=knocks):
            for start, dur, level in k:
                if start <= t < start + dur:
                    return abs(rng.gauss(level, 0.3))
            return c.quiet()

        add("knock", "benign", build(parked_s, d, still, accel), "yes: knocks", name, anchor_east=0)

    for _ in range(counts["wind"]):
        base = rng.uniform(0.2, 0.6)
        gusts = [(rng.randint(0, 590), rng.randint(2, 6), rng.uniform(0.6, 1.2)) for _ in range(rng.randint(2, 6))]
        name, d = c.drift(parked_s)

        def accel(t, b=base, g=gusts):
            for start, dur, level in g:
                if start <= t < start + dur:
                    return abs(rng.gauss(level, 0.1))
            return abs(rng.gauss(b, 0.05))

        add("wind", "benign", build(parked_s, d, still, accel), "yes: wind", name, anchor_east=0)

    for _ in range(counts["multipath"]):
        t0 = rng.randint(60, 500)
        dur = rng.randint(5, 15)
        jump = rng.uniform(20, 50)
        heading = rng.uniform(0, 2 * math.pi)
        name, d = c.drift(parked_s)

        def path(t, t0=t0, dur=dur, j=jump, h=heading):
            return (j * math.cos(h), j * math.sin(h), None) if t0 <= t < t0 + dur else (0.0, 0.0, None)

        add("multipath", "benign", build(parked_s, d, path, lambda t: c.quiet()), "yes: GPS jump", name, anchor_east=0, event_start=t0)

    # Parked near the east boundary: anchor_east is the parked position, 0–30 m inside.
    for _ in range(counts["boundary_parked"]):
        inside = rng.uniform(0, 30)
        anchor = AREA_HALF_M - inside
        name, d = c.drift(parked_s)
        rows = build(parked_s, d, lambda t, a=anchor: (a, 0.0, None), lambda t: c.quiet())
        add("boundary_parked", "benign", rows, "no", name, anchor_east=round(anchor, 1), inside_m=round(inside, 1))

    # Lifted into a vehicle 20–60 m inside the boundary and driven out with little shaking.
    for _ in range(counts["tow_out"]):
        s = 300
        inside = rng.uniform(20, 60)
        anchor = AREA_HALF_M - inside
        t0 = rng.randint(60, 120)
        lift = rng.randint(4, 8)
        v = rng.uniform(5, 10)
        walk = c.walk(lift // 2 + 1)
        vib = rng.uniform(0.3, 0.6)
        name, d = c.drift(s)

        def path(t, a=anchor, t0=t0, lift=lift, v=v):
            return (a + max(0, t - t0 - lift) * v, 0.0, None)

        def accel(t, t0=t0, lift=lift, w=walk, vib=vib):
            if t < t0:
                return c.quiet()
            if t < t0 + lift:
                return w[(t - t0) // 2]
            return abs(rng.gauss(vib, 0.1))

        add("tow_out", "theft", build(s, d, path, accel), "yes: vehicle vibration; lift: WISDM walking", name,
            theft_start=t0, anchor_east=round(anchor, 1), inside_m=round(inside, 1))

    # Rides: start at the centre, ride east at 4–6 m/s.
    for _ in range(counts["ride_exit"]):
        v = rng.uniform(4, 6)
        beyond = rng.uniform(800, 1500)  # keeps riding past the grace period and chirp, then stops
        ride_s = int((AREA_HALF_M + beyond) / v)
        stop_s = rng.randint(30, 60)
        s = ride_s + stop_s
        name, d = c.drift(s)

        def path(t, v=v, ride_s=ride_s):
            return (min(t, ride_s) * v, 0.0, v if t < ride_s else 0.0)

        add("ride_exit", "ride_exit", build(s, d, path, lambda t, rs=ride_s: rng.uniform(1.5, 3.0) if t < rs else c.quiet()),
            "yes: ride vibration", name, exit_at=int(AREA_HALF_M / v), stop_at=ride_s)

    # Rides along the boundary, 0–25 m inside, never crossing it.
    for _ in range(counts["ride_inside"]):
        v = rng.uniform(4, 6)
        inside = rng.uniform(0, 25)
        s = int(2 * (AREA_HALF_M - 30) / v)  # south to north along the east edge, 30 m short of the corners
        name, d = c.drift(s)

        def path(t, v=v, inside=inside):
            return (AREA_HALF_M - inside, -AREA_HALF_M + 30 + t * v, v)

        add("ride_inside", "ride_inside", build(s, d, path, lambda t: rng.uniform(1.5, 3.0)), "yes: ride vibration", name,
            inside_m=round(inside, 1))
    return out


COUNTS = {"drift_only": 40, "theft_carry": 40, "jostle": 30, "knock": 30, "wind": 30, "multipath": 30,
          "boundary_parked": 40, "tow_out": 20, "ride_exit": 20, "ride_inside": 20}


def write_scenarios(scenarios: list[tuple[dict, list[tuple]]]) -> None:
    folder = DATA / "scenarios"
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("*.csv"):
        old.unlink()
    fields = ["id", "kind", "label", "seconds", "synthetic", "drift_source", "theft_start", "event_start",
              "anchor_east", "inside_m", "exit_at", "stop_at"]
    with open(folder / "index.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, restval="")
        w.writeheader()
        for meta, rows in scenarios:
            w.writerow(meta)
            with open(folder / f"{meta['id']}.csv", "w", newline="") as sf:
                sw = csv.writer(sf)
                sw.writerow(["t", "lat", "lon", "speed_mps", "accel_std"])
                sw.writerows(rows)
    with open(folder / "area.json", "w") as f:
        json.dump({"home": HOME, "half_m": AREA_HALF_M, "polygon": AREA}, f, indent=1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--seed", type=int, default=2026)
    args = parser.parse_args()

    print("Downloading datasets (cached in experiments/data/exp2/raw/)")
    gnss_paths, reference_path, wisdm_path = download()

    print("Measuring GPS drift")
    tracks = drift_tracks(gnss_paths, read_reference(reference_path))
    total = write_drift(tracks)
    print(f"  {len(tracks)} sessions, {total['hours']} h of fixes")
    print(f"  drift from the parked (median) position: p50 {total['p50_m']} m, p95 {total['p95_m']} m, p99 {total['p99_m']} m")
    print(f"  error against the surveyed point:        p50 {total['ref_p50_m']} m, p95 {total['ref_p95_m']} m")

    print("Reading WISDM walking")
    walks = walking_windows(wisdm_path)
    all_w = [x for w in walks for x in w]
    print(f"  {len(walks)} walking runs, {len(all_w)} windows; spread p50 {percentile(all_w, 0.5):.2f}, p05 {percentile(all_w, 0.05):.2f} m/s²")

    print("Composing scenarios")
    scenarios = compose(Composer(tracks, walks, args.seed), COUNTS)
    write_scenarios(scenarios)
    print(f"  {len(scenarios)} scenarios in experiments/data/exp2/scenarios/")


if __name__ == "__main__":
    main()
