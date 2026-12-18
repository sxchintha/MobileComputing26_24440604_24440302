"""Experiment 2, live part: edge vs cloud theft detection on a real bike container under network profiles.

    cd backend && PYTHONPATH=. uv run --with matplotlib python -u ../experiments/scripts/exp2_live.py --smoke
    cd backend && PYTHONPATH=. uv run --with matplotlib python -u ../experiments/scripts/exp2_live.py

Needs the stack from `make sim` (Postgres, Mosquitto, router, backend). For every run it resets bike B001,
starts the bike container with one scenario, detection mode and network profile, and records:

- detected, and the time from the start of the theft to the siren (scenario seconds; replayed in real time
  from 15 s before the theft, so network delays are real);
- for the outage profile: whether the siren sounded during the outage (the network is restored after
  OUTAGE_SECONDS) and when the alert reached the database afterwards;
- whether the alert was stored, and its delay from the bike's decision to the database (edge);
- payload bytes the bike sent for theft detection, by message type.

Idle runs (`--idle`) replay a parked drift trace for that many seconds per mode and record only bytes, the
cost of watching a parked bike. Rows are appended to the CSV; the summary and chart are rewritten each time.
Payload bytes leave out MQTT/TCP/TLS overhead (stated as a limitation).
"""

import argparse
import asyncio
import csv
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select, update

from app.config import settings
from app.db import SessionLocal, engine
from app.models import Alert, Bike
from app.seed import service_area
from app.theft_reset import reset
from protocol.envelope import derive_bike_key

ROOT = Path(__file__).resolve().parents[2]
SCENARIOS = ROOT / "experiments" / "data" / "exp2" / "scenarios"
DATA = ROOT / "experiments" / "data" / "exp2"
RESULTS = ROOT / "experiments" / "results" / "exp2"
BIKE = "B001"
PROFILES = ["good4g", "weak3g", "lossy", "outage"]
MODES = ["edge", "cloud"]
LEAD_SECONDS = 15  # real-time replay starts this long before the theft
WAIT_AFTER_THEFT_SECONDS = 60  # give up on a detection this long after the theft started (outside an outage)
OUTAGE_SECONDS = 60  # the outage lasts this long from the start of real-time replay
DELIVERY_WAIT_SECONDS = 180  # after the network returns, wait this long for the alert (TCP retry back-off can exceed 60 s)
FIELDS = ["at", "scenario", "kind", "mode", "profile", "detected", "time_to_siren_s", "siren_during_outage",
          "alert_stored", "alert_delay_s", "decided_on", "bytes", "idle_s"]
DOCKER = shutil.which("docker") or "/Applications/Docker.app/Contents/Resources/bin/docker"
THEFT_LINE = re.compile(r"THEFT decided .*?([\d.]+) s after the theft started")
TRAFFIC_LINE = re.compile(r"TRAFFIC (\{.*\})")


def scenarios(kind: str, count: int) -> list[dict]:
    with (SCENARIOS / "index.csv").open() as file:
        rows = [r for r in csv.DictReader(file) if r["kind"] == kind]
    return rows[:count]


def compose(env: dict[str, str], *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run([DOCKER, "compose", "--profile", "app", *args], cwd=ROOT, env=env, check=check,
                          capture_output=True, text=True)


def netem(profile: str) -> None:
    env = {**os.environ, "PATH": f"{Path(DOCKER).parent}:{os.environ.get('PATH', '')}"}
    subprocess.run([ROOT / "experiments" / "scripts" / "netem_profile.sh", profile], env=env, check=True,
                   stdout=subprocess.DEVNULL)


def bike_logs(env: dict[str, str]) -> str:
    return compose(env, "logs", "--no-log-prefix", "bike", check=False).stdout


async def reset_bike(env: dict[str, str]) -> None:
    await reset(BIKE)
    async with SessionLocal() as session:
        await session.execute(update(Bike).where(Bike.lock_id == BIKE).values(delivery_mode="mqtt"))
        await session.commit()
    compose(env, "rm", "-sf", "bike")
    subprocess.run([DOCKER, "run", "--rm", "-v", "bikeshare_bike_state:/data", "busybox", "rm", "-f",
                    f"/data/{BIKE}.json", f"/data/{BIKE}.tmp", f"/data/{BIKE}.area.json"], check=True,
                   capture_output=True)


def boundary_home(inside_m: float) -> tuple[float, float]:
    """Where to park the bike for a scenario composed `inside_m` metres inside the east edge of its test area.

    Boundary scenarios (towed away, parked near the edge) only mean something at their designed distance from
    the boundary, so the bike is placed that far inside the service area's east edge, at its middle latitude.
    Other scenarios use the bike's usual parking spot."""
    area = service_area()
    lat = (min(p[0] for p in area) + max(p[0] for p in area)) / 2
    crossings = []
    for (lat1, lon1), (lat2, lon2) in zip(area, area[1:] + area[:1], strict=True):
        if (lat1 <= lat < lat2) or (lat2 <= lat < lat1):
            crossings.append(lon1 + (lat - lat1) / (lat2 - lat1) * (lon2 - lon1))
    east = max(crossings)
    return lat, east - inside_m / (111_320.0 * math.cos(math.radians(lat)))


def start_bike(env: dict[str, str], scenario: str, mode: str, skip: float,
               home: tuple[float, float] | None = None) -> dict[str, str]:
    placed = {"BIKE_HOME_LAT": str(home[0]), "BIKE_HOME_LON": str(home[1])} if home else {}
    run_env = {**env, **placed, "BIKE_THEFT": "true", "BIKE_SCENARIO": scenario, "BIKE_DETECTION_MODE": mode,
               "BIKE_DETECTION_RULE": "fusion", "BIKE_SCENARIO_SKIP": str(skip), "BIKE_SCENARIO_SPEED": "1",
               "BIKE_MODE": "mqtt"}
    compose(run_env, "up", "-d", "--no-deps", "--force-recreate", "--wait", "bike")
    return run_env


def wait_for(env: dict[str, str], pattern: str, seconds: float) -> str | None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        logs = bike_logs(env)
        if pattern in logs:
            return logs
        time.sleep(1)
    return None


def traffic(logs: str) -> dict[str, int]:
    found = TRAFFIC_LINE.findall(logs)
    return json.loads(found[-1]) if found else {}


async def stored_alert(since: datetime) -> Alert | None:
    async with SessionLocal() as session:
        return await session.scalar(
            select(Alert).join(Bike, Bike.id == Alert.bike_id)
            .where(Bike.lock_id == BIKE, Alert.received_at >= since, Alert.type != "contact_lost")
            .order_by(Alert.id)
        )


async def theft_run(env: dict[str, str], row: dict, mode: str, profile: str) -> dict:
    await reset_bike(env)
    netem("clear")
    theft_start = float(row["theft_start"])
    skip = max(0.0, theft_start - LEAD_SECONDS)
    started = datetime.now(UTC)
    home = boundary_home(float(row["inside_m"])) if row.get("inside_m") else None
    run_env = start_bike(env, row["id"], mode, skip, home)
    if wait_for(run_env, "replaying", 60) is None:
        raise RuntimeError("bike did not start its scenario")
    netem(profile)
    siren_during_outage = ""
    if profile == "outage":
        time.sleep(OUTAGE_SECONDS)
        siren_during_outage = str(THEFT_LINE.search(bike_logs(run_env)) is not None)
        netem("clear")
        wait = DELIVERY_WAIT_SECONDS
    else:
        wait = LEAD_SECONDS + WAIT_AFTER_THEFT_SECONDS
    deadline = time.monotonic() + wait
    alert = None
    while time.monotonic() < deadline:
        alert = await stored_alert(started)
        if alert is not None and THEFT_LINE.search(bike_logs(run_env)):
            break
        await asyncio.sleep(1)
    await asyncio.sleep(6)  # one more traffic line
    logs = bike_logs(run_env)
    netem("clear")
    match = THEFT_LINE.search(logs)
    delay = ""
    if alert is not None and alert.decided_on == "edge":
        delay = f"{(alert.received_at - alert.detected_at).total_seconds():.2f}"
    return {
        "scenario": row["id"], "kind": row["kind"], "mode": mode, "profile": profile,
        "detected": str(match is not None or alert is not None),
        "time_to_siren_s": match.group(1) if match else "",
        "siren_during_outage": siren_during_outage,
        "alert_stored": str(alert is not None),
        "alert_delay_s": delay,
        "decided_on": alert.decided_on if alert else "",
        "bytes": json.dumps(traffic(logs), sort_keys=True),
        "idle_s": "",
    }


async def idle_run(env: dict[str, str], mode: str, seconds: float) -> dict:
    await reset_bike(env)
    netem("clear")
    run_env = start_bike(env, "drift_only_001", mode, 0.0)
    wait_for(run_env, "replaying", 60)
    time.sleep(seconds)
    logs = bike_logs(run_env)
    return {"scenario": "drift_only_001", "kind": "idle", "mode": mode, "profile": "good4g", "detected": "",
            "time_to_siren_s": "", "siren_during_outage": "", "alert_stored": "", "alert_delay_s": "",
            "decided_on": "", "bytes": json.dumps(traffic(logs), sort_keys=True), "idle_s": str(seconds)}


def append(out: Path, row: dict) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    new = not out.exists()
    with out.open("a", newline="") as file:
        writer = csv.DictWriter(file, FIELDS)
        if new:
            writer.writeheader()
        writer.writerow({"at": datetime.now(UTC).isoformat(timespec="seconds"), **row})


# --- summary -------------------------------------------------------------------------------------------------


def _median(values: list[float]) -> str:
    return f"{statistics.median(values):.1f}" if values else ""


def summarize(out: Path, results: Path) -> None:
    with out.open() as file:
        rows = list(csv.DictReader(file))
    results.mkdir(parents=True, exist_ok=True)
    groups: dict[tuple[str, str, str], list[dict]] = {}
    for r in rows:
        if r["kind"] != "idle":
            groups.setdefault((r["kind"], r["mode"], r["profile"]), []).append(r)
    with (results / "live_summary.csv").open("w", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["kind", "mode", "profile", "runs", "detected", "median_time_to_siren_s",
                         "max_time_to_siren_s", "siren_during_outage", "alerts_stored", "median_alert_delay_s"])
        for (kind, mode, profile), rs in sorted(groups.items()):
            times = [float(r["time_to_siren_s"]) for r in rs if r["time_to_siren_s"]]
            delays = [float(r["alert_delay_s"]) for r in rs if r["alert_delay_s"]]
            during = [r for r in rs if r["siren_during_outage"]]
            writer.writerow([
                kind, mode, profile, len(rs), sum(r["detected"] == "True" for r in rs), _median(times),
                f"{max(times):.1f}" if times else "",
                f"{sum(r['siren_during_outage'] == 'True' for r in during)}/{len(during)}" if during else "",
                sum(r["alert_stored"] == "True" for r in rs), _median(delays),
            ])
    with (results / "live_idle_bytes.csv").open("w", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["mode", "runs", "bytes_per_min", "by_type_per_min"])
        for mode in MODES:
            idle = [r for r in rows if r["kind"] == "idle" and r["mode"] == mode]
            if not idle:
                continue
            per_min: dict[str, float] = {}
            for r in idle:
                for k, v in json.loads(r["bytes"]).items():
                    per_min[k] = per_min.get(k, 0) + v * 60 / float(r["idle_s"]) / len(idle)
            writer.writerow([mode, len(idle), round(sum(per_min.values())),
                             json.dumps({k: round(v) for k, v in sorted(per_min.items())})])
    chart(groups, results)


def chart(groups: dict[tuple[str, str, str], list[dict]], results: Path) -> None:
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return
    colors = {"edge": "#2a78d6", "cloud": "#e0782f"}  # first two hues of the categorical palette
    profiles = [p for p in PROFILES if any(k[2] == p for k in groups)]
    fig, ax = plt.subplots(figsize=(7, 3.6))
    for i, mode in enumerate(MODES):
        xs, ys = [], []
        for j, profile in enumerate(profiles):
            for (kind, m, p), rs in groups.items():
                if m == mode and p == profile:
                    for r in rs:
                        if r["time_to_siren_s"]:
                            xs.append(j + (i - 0.5) * 0.25)
                            ys.append(float(r["time_to_siren_s"]))
        ax.scatter(xs, ys, s=36, color=colors[mode], label=mode, edgecolors="white", linewidths=1, zorder=3)
    ax.set_xticks(range(len(profiles)), profiles)
    ax.set_ylabel("Theft start → siren (s)")
    ax.set_ylim(bottom=0)
    ax.set_title("Time to siren, edge vs cloud, by network profile", loc="left", fontsize=11)
    ax.grid(axis="y", color="#e5e5e5", zorder=0)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    ax.legend(frameon=False, loc="upper left")
    fig.tight_layout()
    fig.savefig(results / "live_time_to_siren.png", dpi=150)
    plt.close(fig)


# --- main ----------------------------------------------------------------------------------------------------


async def run(args: argparse.Namespace) -> None:
    env = {**os.environ, "BIKE_KEY": derive_bike_key(settings.command_master_key, BIKE)}
    try:
        if not args.summary_only:
            plan = [(row, mode, profile) for kind in args.kinds for row in scenarios(kind, args.runs)
                    for profile in args.profiles for mode in args.modes]
            for n, (row, mode, profile) in enumerate(plan, 1):
                began = time.monotonic()
                try:
                    result = await theft_run(env, row, mode, profile)
                except Exception as error:  # noqa: BLE001 - a failed run is reported and skipped
                    print(f"[{n}/{len(plan)}] {row['id']} {mode} {profile}: ERROR {error!r}")
                    continue
                append(args.out, result)
                print(f"[{n}/{len(plan)}] {row['id']} {mode:5} {profile:7} detected={result['detected']:5} "
                      f"siren={result['time_to_siren_s'] or '-':>5} s  outage-siren={result['siren_during_outage'] or '-':5} "
                      f"stored={result['alert_stored']} ({time.monotonic() - began:.0f} s)")
            if args.idle:
                for mode in args.modes:
                    result = await idle_run(env, mode, args.idle)
                    append(args.out, result)
                    print(f"idle {mode}: {result['bytes']}")
        summarize(args.out, args.results)
        print(f"summary: {args.results / 'live_summary.csv'}")
    finally:
        netem("clear")
        await reset(BIKE)
        compose(env, "rm", "-sf", "bike", check=False)
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--smoke", action="store_true", help="one theft scenario, good4g and outage, 30 s idle")
    parser.add_argument("--runs", type=int, default=5, help="scenarios of each kind")
    parser.add_argument("--kinds", nargs="+", default=["theft_carry", "tow_out"])
    parser.add_argument("--modes", nargs="+", default=MODES, choices=MODES)
    parser.add_argument("--profiles", nargs="+", default=PROFILES, choices=PROFILES)
    parser.add_argument("--idle", type=float, default=120, help="seconds of parked replay per mode (0 to skip)")
    parser.add_argument("--out", type=Path, default=DATA / "live.csv")
    parser.add_argument("--results", type=Path, default=RESULTS)
    parser.add_argument("--summary-only", action="store_true")
    args = parser.parse_args()
    if args.smoke:
        args.runs, args.kinds, args.profiles, args.idle = 1, ["theft_carry"], ["good4g", "outage"], 30
        args.out, args.results = DATA / "smoke" / "live.csv", RESULTS / "smoke"
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
