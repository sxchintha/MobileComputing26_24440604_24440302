"""End-to-end unlock test: rider API, backend, broker, router (netem) and bike container.

Run with `make e2e`; it runs every delivery mode. It uses its own database, secrets, bike and MQTT client ID, so development
data is not touched. It recreates the backend and bike containers and removes them afterwards,
and leaves the network profile cleared.
"""

import asyncio
import os
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

DATABASE = "bikeshare_e2e"
BIKE = "B019"
API_PORT = "8099"
MODES = ("mqtt", "poll", "longpoll")
POLL_SECONDS = "5"
ROOT = Path(__file__).resolve().parents[2]
BACKEND_SETTINGS = {
    "BACKEND_JWT_SECRET": "e2e-only-secret-at-least-32-bytes-long",
    "BACKEND_COMMAND_MASTER_KEY": "e2e-only-master-key",
    "BACKEND_COMMAND_SIGNING": "true",
    "BACKEND_COMMAND_TTL_SECONDS": "30",
    "BACKEND_ACK_GRACE_SECONDS": "5",
    "BACKEND_UNLOCK_QOS": "1",
    "BACKEND_MQTT_CLIENT_ID": "bikeshare-backend-e2e",
}
# Set before importing the app, which reads its settings on import. This process reaches the
# containers through their published ports.
os.environ.update(
    BACKEND_SETTINGS,
    BACKEND_DATABASE_URL=f"postgresql+asyncpg://bikeshare:bikeshare@localhost:5432/{DATABASE}",
    BACKEND_MQTT_HOST="localhost",
    BACKEND_MQTT_PORT="1883",
)

import aiomqtt  # noqa: E402
import asyncpg  # noqa: E402
import httpx  # noqa: E402
from sqlalchemy import select, update  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from app.config import settings  # noqa: E402
from app.db import SessionLocal, engine  # noqa: E402
from app.models import OPEN_RIDE_STATUSES, Base, Bike, Command, Ride  # noqa: E402
from app.seed import TEST_PASSWORD, TEST_RIDERS, seed  # noqa: E402
from app.set_mode import set_mode  # noqa: E402
from protocol.envelope import derive_bike_key  # noqa: E402

RIDER = next(iter(TEST_RIDERS))

State = tuple[Ride, Bike, Command]


def compose(env: dict[str, str], *args: str) -> None:
    subprocess.run(["docker", "compose", "--profile", "app", *args], cwd=ROOT, env=env, check=True)


def netem(profile: str) -> None:
    script = ROOT / "experiments" / "scripts" / "netem_profile.sh"
    subprocess.run([script, profile], check=True, stdout=subprocess.DEVNULL)


async def prepare_database() -> None:
    url = make_url(settings.database_url)
    conn = await asyncpg.connect(
        user=url.username, password=url.password, host=url.host, port=url.port, database="postgres"
    )
    try:
        if not await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", DATABASE):
            await conn.execute(f'CREATE DATABASE "{DATABASE}"')
    finally:
        await conn.close()
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)
    async with SessionLocal() as session:
        await seed(session)


async def mark_offline() -> None:
    """So that "locked" can only mean the new bike container has reported in."""
    async with SessionLocal() as session:
        await session.execute(update(Bike).where(Bike.lock_id == BIKE).values(lock_state="offline"))
        await session.commit()


async def clear_broker() -> None:
    """Remove the test bike's retained status, and the sessions the broker keeps for the test clients."""
    async with aiomqtt.Client(settings.mqtt_host, settings.mqtt_port, identifier=BIKE, clean_session=True) as client:
        await client.publish(f"bikes/{BIKE}/status", b"", qos=1, retain=True)
    backend_id = BACKEND_SETTINGS["BACKEND_MQTT_CLIENT_ID"]
    async with aiomqtt.Client(settings.mqtt_host, settings.mqtt_port, identifier=backend_id, clean_session=True):
        pass


async def end_open_rides() -> None:
    """Free the rider and bike for the next scenario without going through parking."""
    async with SessionLocal() as session:
        await session.execute(update(Ride).where(Ride.status.in_(OPEN_RIDE_STATUSES)).values(status="ended"))
        await session.execute(update(Bike).values(status="available"))
        await session.commit()


async def bike_lock_state() -> str:
    async with SessionLocal() as session:
        return (await session.scalars(select(Bike.lock_state).where(Bike.lock_id == BIKE))).one()


async def state_of(ride_id: int) -> State:
    async with SessionLocal() as session:
        ride = await session.get_one(Ride, ride_id)
        bike = await session.get_one(Bike, ride.bike_id)
        command = (
            await session.scalars(select(Command).where(Command.ride_id == ride_id, Command.type == "UNLOCK"))
        ).one()
    return ride, bike, command


async def until(what: str, timeout: float, ride_id: int, condition: Callable[[State], bool]) -> State:
    deadline = time.monotonic() + timeout
    while True:
        state = await state_of(ride_id)
        if condition(state):
            return state
        if time.monotonic() > deadline:
            ride, bike, command = state
            raise AssertionError(
                f"no {what} after {timeout} s: ride {ride.status}, bike {bike.status}/{bike.lock_state}, "
                f"ack {command.ack_status}"
            )
        await asyncio.sleep(0.1)


async def unlock(api: httpx.AsyncClient) -> int:
    response = await api.post("/rides/unlock", json={"bike_qr": f"BIKE-{BIKE}"})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def seconds_to_open(ride: Ride) -> float:
    assert ride.started_at is not None
    return (ride.started_at - ride.requested_at).total_seconds()


async def long_outage(api: httpx.AsyncClient, mode: str) -> None:
    netem("outage")
    ride_id = await unlock(api)
    await until("failed ride", 45, ride_id, lambda s: s[0].status == "failed")
    netem("clear")
    if mode == "mqtt":
        # TCP backs off during the outage, so the queued command can take a while to arrive.
        await until("late command reply", 90, ride_id, lambda s: s[2].ack_status is not None)
    else:
        # An expired command is not handed out over HTTP, unless it was already on its way when the
        # link dropped. Wait long enough for the bike to ask again.
        await asyncio.sleep(40)
    ride, bike, command = await state_of(ride_id)
    allowed = ("expired",) if mode == "mqtt" else (None, "expired")
    assert command.ack_status in allowed, command.ack_status
    assert (ride.status, bike.status, bike.lock_state) == ("failed", "available", "locked")
    print(f"PASS {mode} long outage: ride failed, the late unlock did not open the bike (ack {command.ack_status})")


async def short_outage(api: httpx.AsyncClient, mode: str) -> None:
    netem("outage")
    ride_id = await unlock(api)
    await asyncio.sleep(8)
    assert (await state_of(ride_id))[0].status == "pending_unlock", "the bike was reached during an outage"
    netem("clear")
    ride, bike, _ = await until("active ride", 25, ride_id, lambda s: s[0].status == "active")
    assert bike.lock_state == "unlocked"
    print(f"PASS {mode} short outage: unlock delivered afterwards, opened {seconds_to_open(ride):.1f} s after request")


async def good_network(api: httpx.AsyncClient, mode: str) -> None:
    netem("good4g")
    ride_id = await unlock(api)
    ride, bike, command = await until("active ride", 10, ride_id, lambda s: s[0].status == "active")
    assert (bike.status, bike.lock_state, command.ack_status) == ("in_ride", "unlocked", "ok")
    print(f"PASS {mode} good 4G: opened {seconds_to_open(ride):.2f} s after request")


async def run_scenarios(env: dict[str, str], mode: str) -> None:
    netem("clear")
    # The new containers must not see the retained status of the previous mode's bike.
    await clear_broker()
    await end_open_rides()
    await set_mode(BIKE, mode)
    await mark_offline()
    env = env | {"BIKE_MODE": mode}
    compose(env, "up", "-d", "--force-recreate", "--no-deps", "--wait", "backend", "bike")
    async with asyncio.timeout(30):
        while await bike_lock_state() != "locked":
            await asyncio.sleep(0.2)
    async with httpx.AsyncClient(base_url=f"http://localhost:{API_PORT}") as api:
        login = await api.post("/auth/login", json={"email": RIDER, "password": TEST_PASSWORD})
        assert login.status_code == 200, login.text
        api.headers["Authorization"] = f"Bearer {login.json()['token']}"
        for scenario in (long_outage, short_outage, good_network):
            await scenario(api, mode)
            await end_open_rides()


async def main() -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".env") as env_file:
        env_file.writelines(f"{name}={value}\n" for name, value in BACKEND_SETTINGS.items())
        env_file.flush()
        env = os.environ | {
            "APP_ENV_FILE": env_file.name,
            "APP_DB_NAME": DATABASE,
            "APP_PORT": API_PORT,
            "BIKE_ID": BIKE,
            "BIKE_POLL_SECONDS": POLL_SECONDS,
            "BIKE_KEY": derive_bike_key(settings.command_master_key, BIKE),
            # Inside the container and not on the volume, so every run starts with a fresh locked bike.
            "BIKE_STATE_FILE": "/tmp/bike.json",
        }
        compose(env, "rm", "--stop", "--force", "backend", "bike")
        compose(env, "up", "-d", "--build", "--wait", "postgres", "mosquitto", "router")
        compose(env, "build", "backend")
        await prepare_database()
        try:
            for mode in MODES:
                await run_scenarios(env, mode)
        except BaseException:
            compose(env, "logs", "--tail", "40", "backend", "bike")
            raise
        finally:
            netem("clear")
            compose(env, "rm", "--stop", "--force", "backend", "bike")
            await clear_broker()
            await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
