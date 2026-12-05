"""Experiment 1: repeated unlocks for each delivery variant and network profile, one CSV row each.

    cd backend && PYTHONPATH=. uv run python -u ../experiments/scripts/exp1_unlock.py --runs 100
    cd backend && PYTHONPATH=. uv run python -u ../experiments/scripts/exp1_unlock.py --idle 600

It uses the end-to-end test's database, secrets and bike, so do not run both at once. It recreates the
backend and bike containers for each condition and removes them at the end. Rows are appended to the
CSV, and running again with the same file does only the runs still missing. The lock's traffic is
recorded on the router, into a folder beside the CSV; exp1_traffic.py summarizes it. With --idle,
each condition is only recorded for that many seconds, with no unlocks.
"""

import argparse
import asyncio
import os
import random
import statistics
import subprocess
import tempfile
import time
import traceback
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

# Imported before the app is: it points the app at the end-to-end database and secrets.
import e2e_unlock as e2e
import exp1_traffic as traffic
import exp1_trial as trial
import httpx

from protocol.envelope import derive_bike_key

DEFAULT_OUT = e2e.ROOT / "experiments" / "data" / "exp1" / "unlocks.csv"
# Failures of the setup itself, not unlocks that failed, which are results.
MAX_ERRORS_IN_A_ROW = 3
# Before an idle recording, so that the new bike's connecting is not counted.
IDLE_SETTLE_SECONDS = 15
ROUTER = ("docker", "compose", "exec", "-T", "router")


def tcpdump_script(subnet: str, host: str) -> str:
    """Record the host's packets on the router's interface towards `subnet`, writing pcap to stdout."""
    interface = f"$(ip -o -4 addr show to {subnet} | awk '{{print $2}}')"
    # 96 bytes keep the headers, and leave tokens and message bodies out of the committed data.
    return f'exec tcpdump -i "{interface}" -n -U -s 96 -w - ip and host {host}'


def start_tcpdump(file: BinaryIO) -> subprocess.Popen[bytes]:
    script = tcpdump_script("172.30.0.0/24", traffic.BIKE_IP)
    return subprocess.Popen([*ROUTER, "sh", "-c", script], cwd=e2e.ROOT, stdout=file)


def stop_tcpdump() -> None:
    # Ending `docker compose exec` would leave tcpdump running in the router.
    subprocess.run([*ROUTER, "pkill", "-INT", "-x", "tcpdump"], cwd=e2e.ROOT, check=False)


def capture_folder(out: Path) -> Path:
    return out.with_name(f"{out.stem}_pcap")


@contextmanager
def recording(folder: Path, kind: str, condition: trial.Condition) -> Iterator[None]:
    """Record the lock's traffic while the block runs, and list the file in the folder's index."""
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{kind}_{condition.variant}_{condition.profile}_ttl{condition.ttl_s}_{time.time_ns() // 1_000_000}.pcap"
    stop_tcpdump()  # one left behind by an interrupted run
    with (folder / name).open("wb") as file:
        process = start_tcpdump(file)
        time.sleep(1)
        if process.poll() is not None:
            raise RuntimeError("tcpdump did not start on the router; rebuild it with `make up`")
        started = time.time()
        try:
            yield
        finally:
            ended = time.time()
            stop_tcpdump()
            process.wait(timeout=10)
            traffic.append_index(
                folder,
                traffic.Capture(name, kind, condition.variant, condition.profile, condition.ttl_s, started, ended),
            )


async def start(env: dict[str, str], env_file: Path, condition: trial.Condition) -> None:
    """Fresh backend and bike containers for one condition, on its network profile."""
    variant = trial.VARIANTS[condition.variant]
    e2e.netem("clear")
    # Stopped first, so the previous bike cannot report in and be mistaken for the new one.
    e2e.compose(env, "stop", "bike", "backend")
    await e2e.clear_broker()
    await trial.expire_pending_commands()
    await e2e.end_open_rides()
    await e2e.set_mode(e2e.BIKE, variant.mode)
    await e2e.mark_offline()
    backend_settings = e2e.BACKEND_SETTINGS | {
        "BACKEND_COMMAND_TTL_SECONDS": str(condition.ttl_s),
        "BACKEND_UNLOCK_QOS": str(variant.unlock_qos),
    }
    env_file.write_text("".join(f"{name}={value}\n" for name, value in backend_settings.items()))
    env = env | {"BIKE_MODE": variant.mode, "BIKE_POLL_SECONDS": str(variant.poll_seconds or 5)}
    e2e.compose(env, "up", "-d", "--force-recreate", "--no-deps", "--wait", "backend", "bike")
    await trial.wait_until_ready(e2e.BIKE, 30)
    e2e.netem(trial.base_profile(condition.profile))


async def log_in(api: httpx.AsyncClient) -> None:
    response = await api.post("/auth/login", json={"email": e2e.RIDER, "password": e2e.TEST_PASSWORD})
    response.raise_for_status()
    api.headers["Authorization"] = f"Bearer {response.json()['token']}"


def summarize(out: Path, condition: trial.Condition) -> str:
    rows = [
        row
        for row in trial.read_rows(out)
        if (row["variant"], row["profile"], int(row["ttl_s"]))
        == (condition.variant, condition.profile, condition.ttl_s)
    ]
    times = [float(row["ack_s"]) for row in rows if row["ride_status"] == "active" and row["ack_s"]]
    median = f", median {statistics.median(times):.2f} s to acknowledgement" if times else ""
    return f"{sum(row['ride_status'] == 'active' for row in rows)}/{len(rows)} succeeded{median}"


async def run_condition(
    env: dict[str, str], env_file: Path, out: Path, condition: trial.Condition, runs: int
) -> None:
    name = f"{condition.variant} {condition.profile} ttl={condition.ttl_s}"
    done = trial.recorded(out)[(condition.variant, condition.profile, condition.ttl_s)]
    if done >= runs:
        print(f"{name}: already has {done} runs")
        return
    rng = random.Random()
    await start(env, env_file, condition)
    async with httpx.AsyncClient(base_url=f"http://localhost:{e2e.API_PORT}") as api:
        await log_in(api)
        errors = 0
        with recording(capture_folder(out), "runs", condition):
            while done < runs:
                try:
                    ride_id, row = await trial.measure(api, e2e.BIKE, condition, done + 1, e2e.netem, rng)
                    trial.append_row(out, row)
                    done += 1
                    print(f"{name} {done}/{runs}: ride {row.ride_status}, ack {row.ack_status} after {row.ack_s} s")
                    await trial.lock_again(api, e2e.BIKE, ride_id, condition)
                    errors = 0
                except Exception:  # a long unattended run should recover from one broken step
                    errors += 1
                    traceback.print_exc()
                    if errors == MAX_ERRORS_IN_A_ROW:
                        raise
                    await start(env, env_file, condition)
    print(f"DONE {name}: {summarize(out, condition)}")


async def record_idle(
    env: dict[str, str], env_file: Path, out: Path, condition: trial.Condition, seconds: float
) -> None:
    """Record a bike that nobody unlocks: what staying reachable costs."""
    name = f"idle {condition.variant} {condition.profile}"
    folder = capture_folder(out)
    wanted = ("idle", condition.variant, condition.profile, condition.ttl_s)
    if any(
        (c.kind, c.variant, c.profile, c.ttl_s) == wanted and c.ended - c.started >= seconds
        for c in traffic.read_index(folder)
    ):
        print(f"{name}: already recorded")
        return
    await start(env, env_file, condition)
    await asyncio.sleep(IDLE_SETTLE_SECONDS)
    print(f"{name}: recording for {seconds:.0f} s")
    with recording(folder, "idle", condition):
        await asyncio.sleep(seconds)


async def run(args: argparse.Namespace) -> None:
    trial.recorded(args.out)  # refuse a file with other columns before starting anything
    grace = int(e2e.BACKEND_SETTINGS["BACKEND_ACK_GRACE_SECONDS"])
    with tempfile.TemporaryDirectory() as directory:
        env_file = Path(directory) / "backend.env"
        env_file.touch()
        env = os.environ | {
            "APP_ENV_FILE": str(env_file),
            "APP_DB_NAME": e2e.DATABASE,
            "APP_PORT": e2e.API_PORT,
            "BIKE_ID": e2e.BIKE,
            "BIKE_KEY": derive_bike_key(e2e.settings.command_master_key, e2e.BIKE),
            "BIKE_STATE_FILE": "/tmp/bike.json",
        }
        e2e.compose(env, "rm", "--stop", "--force", "backend", "bike")
        e2e.compose(env, "up", "-d", "--build", "--wait", "postgres", "mosquitto", "router")
        e2e.compose(env, "build", "backend")
        await e2e.prepare_database()
        await trial.give_pass(e2e.RIDER)
        # Without unlocks, the outage profile is the same network as good4g.
        profiles = [p for p in args.profiles if not (args.idle and p == "outage")]
        try:
            for profile in profiles:
                for variant in args.variants:
                    condition = trial.Condition(variant, profile, args.ttl, grace)
                    if args.idle:
                        await record_idle(env, env_file, args.out, condition, args.idle)
                    else:
                        await run_condition(env, env_file, args.out, condition, args.runs)
        except BaseException:
            e2e.compose(env, "logs", "--tail", "40", "backend", "bike")
            raise
        finally:
            e2e.netem("clear")
            e2e.compose(env, "rm", "--stop", "--force", "backend", "bike")
            await e2e.clear_broker()
            await e2e.engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--runs", type=int, default=100, help="unlocks per condition (default 100)")
    parser.add_argument("--variants", nargs="+", choices=list(trial.VARIANTS), default=list(trial.VARIANTS))
    parser.add_argument("--profiles", nargs="+", choices=trial.PROFILES, default=list(trial.PROFILES))
    parser.add_argument("--idle", type=float, metavar="SECONDS", help="record idle traffic instead of unlocking")
    parser.add_argument("--ttl", type=int, default=30, help="command expiry in seconds (default 30)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help=f"CSV file (default {DEFAULT_OUT})")
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
