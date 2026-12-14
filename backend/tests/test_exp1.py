"""The Experiment 1 trial and runner, against the app on a real port. Containers and netem are faked."""

import asyncio
import os
import random
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from httpx import AsyncClient

from app.config import settings
from app.main import app
from app.reconcile import run_sweeper
from app.set_mode import set_mode
from bike_simulator.__main__ import BikeSettings, connect
from bike_simulator.bike import Bike
from protocol.envelope import MessageType, derive_bike_key
from tests.conftest import auth_headers
from tests.test_mqtt import ack_body, bike_and_ride, commands, from_bike
from tests.test_polling import KEY, fresh_inbox, server  # noqa: F401  (fixtures)
from tests.test_unlock import RICH

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "experiments" / "scripts"))
import exp1_trial as trial  # noqa: E402

# Importing the runner sets the end-to-end test's variables, which the other tests must not see.
saved_environment = dict(os.environ)
import exp1_unlock as runner  # noqa: E402

os.environ.clear()
os.environ.update(saved_environment)

POLL = trial.Condition("test-poll", "good4g", ttl_s=30, grace_s=5)


@pytest.fixture(autouse=True)
def quick_variant(monkeypatch):
    monkeypatch.setitem(trial.VARIANTS, "test-poll", trial.Variant("poll", poll_seconds=0.1))
    monkeypatch.setattr(trial, "MIN_DELAY_SPREAD_SECONDS", 0.1)


@pytest.fixture
async def api(server: str) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(base_url=server) as client:
        client.headers.update(await auth_headers(client, RICH))
        yield client


@pytest.fixture
async def polling_bike(server: str, tmp_path: Path) -> AsyncIterator[None]:
    await set_mode("B001", "poll")
    bike_settings = BikeSettings(id="B001", key=KEY, mode="poll", poll_seconds=0.1, api_url=server)
    task = asyncio.create_task(connect(Bike("B001", KEY, tmp_path / "B001.json"), bike_settings))
    yield
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.fixture
async def quick_expiry(monkeypatch) -> AsyncIterator[None]:
    """Unanswered unlocks fail after a second."""
    monkeypatch.setattr(settings, "command_ttl_seconds", 1)
    monkeypatch.setattr(settings, "ack_grace_seconds", 0)
    task = asyncio.create_task(run_sweeper())
    yield
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def no_shaping(profile: str) -> None:
    pass


async def measure(api: AsyncClient, condition: trial.Condition, shape: trial.Shape = no_shaping, number: int = 1):
    return await trial.measure(api, "B001", condition, number, shape, random.Random(1))


async def test_a_bike_can_be_unlocked_again_and_again(api, polling_bike):
    await trial.give_pass(RICH)

    for number in (1, 2):
        ride_id, row = await measure(api, POLL, number=number)

        assert (row.ride_status, row.ack_status, row.ghost, row.trial) == ("active", "ok", False, number)
        assert row.sent_s is not None and row.open_s is not None and row.ack_s is not None
        assert 0 <= row.open_s <= row.ack_s

        await trial.lock_again(api, "B001", ride_id, POLL)

        bike, ride = await bike_and_ride(ride_id)
        assert (ride.status, ride.fare_cents, bike.status, bike.lock_state) == ("ended", 0, "available", "locked")


async def test_an_unanswered_unlock_is_recorded_as_failed(api, quick_expiry):
    await set_mode("B001", "poll")

    ride_id, row = await measure(api, POLL)

    assert (row.ride_status, row.ack_status, row.ghost) == ("failed", None, False)
    assert (row.sent_s, row.open_s, row.ack_s) == (None, None, None)
    await trial.lock_again(api, "B001", ride_id, POLL)


async def test_a_bike_that_opens_too_late_is_recorded_as_a_ghost_unlock(api, quick_expiry):
    async def answer_after_the_ride_failed() -> None:
        while not (unlocks := await commands("UNLOCK")) or (await bike_and_ride(unlocks[0].ride_id))[1].status != "failed":
            await asyncio.sleep(0.05)
        await app.state.inbox.handle("bikes/B001/ack", from_bike(MessageType.ACK, ack_body(unlocks[0])))

    late = asyncio.create_task(answer_after_the_ride_failed())

    _, row = await measure(api, trial.Condition("mqtt-qos1", "good4g", ttl_s=1, grace_s=0))

    await late
    assert (row.ride_status, row.ack_status, row.ghost) == ("failed", "ok", True)
    assert row.open_s is not None


async def test_an_outage_surrounds_the_request_and_is_recorded(api, polling_bike, monkeypatch):
    monkeypatch.setattr(trial, "OUTAGE_SECONDS", (0.2, 0.4))
    applied: list[str] = []

    _, row = await measure(api, trial.Condition("test-poll", "outage", ttl_s=30, grace_s=5), applied.append)

    assert applied == ["outage", "good4g"]
    assert row.outage_s is not None and 0.2 <= row.outage_s <= 0.4
    assert row.restored_s is not None and 0 <= row.restored_s <= 1


async def test_the_network_is_restored_when_the_request_fails(monkeypatch):
    monkeypatch.setattr(trial, "OUTAGE_SECONDS", (0.1, 0.1))
    applied: list[str] = []

    async with AsyncClient(base_url="http://127.0.0.1:1") as nowhere:
        with pytest.raises(Exception, match="connect"):
            await measure(nowhere, trial.Condition("test-poll", "outage", ttl_s=30, grace_s=5), applied.append)

    assert applied == ["outage", "good4g"]


def test_runs_already_in_the_file_are_counted(tmp_path):
    out = tmp_path / "runs.csv"
    row = trial.Row("longpoll", "lossy", 30, 1, "2026-12-08T10:00:00+00:00", 0.5, None, None, "active", "ok", False,
                    0.1, 0.2, 0.3)  # fmt: skip
    trial.append_row(out, row)
    trial.append_row(out, row)

    assert trial.recorded(out) == {("longpoll", "lossy", 30): 2}

    out.write_text("something,else\n1,2\n")
    with pytest.raises(SystemExit):
        trial.recorded(out)


@pytest.fixture
async def faked_containers(server: str, tmp_path: Path, monkeypatch) -> AsyncIterator[list[dict[str, str]]]:
    """`compose up` of the bike starts one in this process, and recording runs a stand-in for tcpdump.

    Returns the backend settings each start was given.
    """
    bikes: list[asyncio.Task[None]] = []
    starts: list[dict[str, str]] = []

    def compose(env: dict[str, str], *args: str) -> None:
        if args[0] != "up":
            return
        if "backend" in args:
            # The bike must wait: started alongside, its first request would fail.
            assert "bike" not in args and "--wait" in args
            lines = Path(env["APP_ENV_FILE"]).read_text().splitlines()
            starts.append(dict(line.split("=", 1) for line in lines))
            return
        assert len(starts) > len(bikes), "the bike was started before its backend"
        for task in bikes:
            task.cancel()
        key = derive_bike_key(settings.command_master_key, "B019")
        bike_settings = BikeSettings(id="B019", key=key, mode=env["BIKE_MODE"], poll_seconds=0.1, api_url=server)
        bike = Bike("B019", key, tmp_path / f"B019-{len(starts)}.json")
        bikes.append(asyncio.create_task(connect(bike, bike_settings)))

    async def clear_broker() -> None:
        pass

    recorders: list[subprocess.Popen[bytes]] = []

    def start_tcpdump(file) -> subprocess.Popen[bytes]:
        recorders.append(subprocess.Popen(["sleep", "30"], stdout=file))
        return recorders[-1]

    def stop_tcpdump() -> None:
        for recorder in recorders:
            recorder.terminate()

    monkeypatch.setattr(runner, "start_tcpdump", start_tcpdump)
    monkeypatch.setattr(runner, "stop_tcpdump", stop_tcpdump)
    monkeypatch.setattr(runner.e2e, "compose", compose)
    monkeypatch.setattr(runner.e2e, "netem", no_shaping)
    monkeypatch.setattr(runner.e2e, "clear_broker", clear_broker)
    monkeypatch.setattr(runner.e2e, "RIDER", RICH)
    monkeypatch.setattr(runner.e2e, "API_PORT", server.rsplit(":", 1)[1])
    await trial.give_pass(RICH)
    yield starts
    for task in bikes:
        task.cancel()
    await asyncio.gather(*bikes, return_exceptions=True)


async def run_condition(tmp_path: Path, runs: int) -> None:
    env_file, out = tmp_path / "backend.env", tmp_path / "runs.csv"
    overall = runner.plan(out, [POLL], runs, idle=None)
    await runner.run_condition({"APP_ENV_FILE": str(env_file)}, env_file, out, POLL, runs, overall)


def test_the_main_run_leaves_out_the_keepalive_sweep():
    assert not set(trial.MAIN_VARIANTS) & set(trial.KEEPALIVE_VARIANTS)
    assert {variant.keepalive_s for variant in trial.MAIN_VARIANTS.values()} == {trial.DEFAULT_KEEPALIVE_SECONDS}
    assert [trial.KEEPALIVE_VARIANTS[name].keepalive_s for name in trial.KEEPALIVE_VARIANTS] == [10, 20, 30]


async def test_the_bike_is_started_with_its_variants_keepalive(tmp_path, faked_containers, monkeypatch):
    monkeypatch.setitem(trial.VARIANTS, "test-keepalive", trial.Variant("poll", poll_seconds=0.1, keepalive_s=15))
    started: list[str] = []
    real_compose = runner.e2e.compose

    def compose(env: dict[str, str], *args: str) -> None:
        if args[0] == "up" and "bike" in args:
            started.append(env["BIKE_MQTT_KEEPALIVE"])
        real_compose(env, *args)

    monkeypatch.setattr(runner.e2e, "compose", compose)
    env_file = tmp_path / "backend.env"
    for name in ("test-keepalive", "test-poll"):
        await runner.start({"APP_ENV_FILE": str(env_file)}, env_file, trial.Condition(name, "good4g", 30, 5))

    assert started == ["15", "60"]


async def test_a_rerun_does_only_the_missing_runs(tmp_path, faked_containers, capsys):
    await run_condition(tmp_path, runs=2)
    await run_condition(tmp_path, runs=2)
    await run_condition(tmp_path, runs=3)

    rows = trial.read_rows(tmp_path / "runs.csv")
    assert [(row["trial"], row["ride_status"]) for row in rows] == [("1", "active"), ("2", "active"), ("3", "active")]
    assert "overall 100% (3/3 runs)" in capsys.readouterr().out
    assert len(faked_containers) == 2
    assert faked_containers[0]["BACKEND_COMMAND_TTL_SECONDS"] == "30"
    assert faked_containers[0]["BACKEND_UNLOCK_QOS"] == "1"
    recorded = runner.traffic.read_index(tmp_path / "runs_pcap")
    assert [(c.kind, c.variant) for c in recorded] == [("runs", "test-poll")] * 2
    assert all((tmp_path / "runs_pcap" / c.file).exists() and c.ended > c.started for c in recorded)


async def test_a_broken_step_restarts_the_containers(tmp_path, faked_containers, monkeypatch):
    lock_again = trial.lock_again
    broken: list[int] = []

    async def fail_once(api, bike_code, ride_id, condition) -> None:
        if not broken:
            broken.append(ride_id)
            raise TimeoutError("park never confirmed")
        await lock_again(api, bike_code, ride_id, condition)

    monkeypatch.setattr(trial, "lock_again", fail_once)

    await run_condition(tmp_path, runs=2)

    assert [row["ride_status"] for row in trial.read_rows(tmp_path / "runs.csv")] == ["active", "active"]
    assert len(faked_containers) == 2


async def test_idle_traffic_is_recorded_once_per_condition(tmp_path, faked_containers, monkeypatch):
    monkeypatch.setattr(runner, "IDLE_SETTLE_SECONDS", 0)
    env_file, out = tmp_path / "backend.env", tmp_path / "runs.csv"

    for _ in range(2):
        overall = runner.plan(out, [POLL], 100, idle=0.2)
        await runner.record_idle({"APP_ENV_FILE": str(env_file)}, env_file, out, POLL, 0.2, overall)

    assert str(runner.plan(out, [POLL], 100, idle=0.2)) == "overall 100% (1/1 recordings)"

    [recorded] = runner.traffic.read_index(tmp_path / "runs_pcap")
    assert recorded.kind == "idle" and recorded.ended - recorded.started >= 0.2
    assert len(faked_containers) == 1
    assert await commands("UNLOCK") == []
