"""One Experiment 1 unlock: request it, record what happens, and lock the bike again.

Outcomes are read from the database, where the backend's and the bike's times come from one clock.
exp1_unlock.py starts the containers, shapes the network and repeats this.
"""

import asyncio
import csv
import random
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from sqlalchemy import or_, select, update

from app.db import SessionLocal
from app.models import OPEN_RIDE_STATUSES, Bike, Command, Plan, Ride, Spot, User, UserPackage
from protocol.envelope import MessageType

PROFILES = ("good4g", "weak3g", "lossy", "outage")
OUTAGE_SECONDS = (10, 30)
# Each request waits a random time first, so unlocks do not line up with the bike's poll timer.
MIN_DELAY_SPREAD_SECONDS = 2
# A queued MQTT command can arrive long after an outage, because TCP backs off.
MQTT_SETTLE_SECONDS = 90
PARK_ATTEMPTS = 6
# The bike's own default, so that the main run is unchanged by the option.
DEFAULT_KEEPALIVE_SECONDS = 60

Shape = Callable[[str], None]


@dataclass(frozen=True)
class Variant:
    mode: str
    unlock_qos: int = 1
    poll_seconds: float | None = None
    keepalive_s: int = DEFAULT_KEEPALIVE_SECONDS  # MQTT only

    @property
    def settle_seconds(self) -> float:
        """How long to keep waiting for the bike's reply once the ride has been decided."""
        return MQTT_SETTLE_SECONDS if self.mode == "mqtt" else (self.poll_seconds or 0) + 10


# What the main run covers.
MAIN_VARIANTS = {
    "mqtt-qos0": Variant("mqtt", unlock_qos=0),
    "mqtt-qos1": Variant("mqtt"),
    **{f"poll-{n}s": Variant("poll", poll_seconds=n) for n in (2, 5, 30, 60)},
    "longpoll": Variant("longpoll"),
}
# The keepalive sweep: QoS 1 with other keepalives. The 60 s point is mqtt-qos1 in the main run.
KEEPALIVE_VARIANTS = {f"mqtt-qos1-ka{n}": Variant("mqtt", keepalive_s=n) for n in (10, 20, 30)}
VARIANTS = MAIN_VARIANTS | KEEPALIVE_VARIANTS


@dataclass(frozen=True)
class Condition:
    variant: str
    profile: str
    ttl_s: int
    grace_s: int

    @property
    def ready_timeout(self) -> float:
        # Long enough for several relocks of a bike that opened too late.
        return 5 * (self.ttl_s + self.grace_s + (VARIANTS[self.variant].poll_seconds or 0)) + MQTT_SETTLE_SECONDS


@dataclass
class Row:
    """One unlock. Times ending in `_s` are seconds; the last three count from the rider's request."""

    variant: str
    profile: str
    ttl_s: int
    trial: int
    requested_at: str
    delay_s: float
    outage_s: float | None
    restored_s: float | None  # request to network back
    ride_status: str  # active: the rider was told it worked; failed: that it did not
    ack_status: str | None  # empty if the bike never answered
    ghost: bool  # the ride failed but the bike opened
    sent_s: float | None  # published to the broker, or fetched by the bike
    open_s: float | None  # the bike opened
    ack_s: float | None  # the backend had the bike's answer


FIELDS = [field.name for field in fields(Row)]


@dataclass
class Snapshot:
    ride: Ride
    unlock: Command
    relocked: bool


def base_profile(profile: str) -> str:
    """The network between outages."""
    return "good4g" if profile == "outage" else profile


async def snapshot(ride_id: int) -> Snapshot:
    async with SessionLocal() as session:
        ride = await session.get_one(Ride, ride_id)
        commands = (await session.scalars(select(Command).where(Command.ride_id == ride_id))).all()
    [unlock] = [c for c in commands if c.type == MessageType.UNLOCK]
    return Snapshot(ride, unlock, relocked=any(c.type == MessageType.LOCK for c in commands))


async def watch(ride_id: int, timeout: float, done: Callable[[Snapshot], bool]) -> Snapshot:
    """The ride as soon as `done` holds, or as it is when the time runs out."""
    deadline = time.monotonic() + timeout
    while True:
        state = await snapshot(ride_id)
        if done(state) or time.monotonic() >= deadline:
            return state
        await asyncio.sleep(0.1)


async def wait_until_ready(bike_code: str, timeout: float) -> None:
    """Wait until the bike is locked, free and has no open ride."""
    async with asyncio.timeout(timeout):
        while True:
            async with SessionLocal() as session:
                bike = (await session.scalars(select(Bike).where(Bike.lock_id == bike_code))).one()
                open_ride = await session.scalar(
                    select(Ride.id).where(Ride.bike_id == bike.id, Ride.status.in_(OPEN_RIDE_STATUSES)).limit(1)
                )
            if (bike.status, bike.lock_state, open_ride) == ("available", "locked", None):
                return
            await asyncio.sleep(0.1)


async def give_pass(email: str) -> None:
    """So that hundreds of rides do not empty the test rider's wallet."""
    now = datetime.now(UTC)
    async with SessionLocal() as session:
        user = (await session.scalars(select(User).where(User.email == email))).one()
        plan = (await session.scalars(select(Plan).where(Plan.kind == "pass").limit(1))).one()
        session.add(UserPackage(user_id=user.id, plan_id=plan.id, starts_at=now, ends_at=now + timedelta(days=30)))
        await session.commit()


async def expire_pending_commands() -> None:
    """After an interrupted run, a fresh bike must not receive the old run's commands."""
    now = datetime.now(UTC)
    async with SessionLocal() as session:
        await session.execute(
            update(Command).where(Command.acked_at.is_(None), Command.expires_at > now).values(expires_at=now)
        )
        await session.commit()


def settled(state: Snapshot, variant: Variant) -> bool:
    if state.unlock.ack_status is not None:
        return True
    # Over HTTP, a command that expired without being fetched can no longer reach the bike.
    return variant.mode != "mqtt" and state.unlock.delivered_at is None and state.ride.status == "failed"


def to_row(
    condition: Condition,
    trial: int,
    state: Snapshot,
    delay_s: float,
    outage_s: float | None,
    restored_s: float | None,
) -> Row:
    ride, unlock = state.ride, state.unlock

    def since_request(moment: datetime | None) -> float | None:
        return None if moment is None else round((moment - ride.requested_at).total_seconds(), 3)

    # Without an "ok" answer, the ride's start time comes from a state report, if the bike opened at all.
    opened_at = unlock.lock_ts if unlock.ack_status in ("ok", "duplicate") else ride.started_at
    return Row(
        variant=condition.variant,
        profile=condition.profile,
        ttl_s=condition.ttl_s,
        trial=trial,
        requested_at=ride.requested_at.isoformat(),
        delay_s=round(delay_s, 3),
        outage_s=None if outage_s is None else round(outage_s, 3),
        restored_s=None if restored_s is None else round(restored_s, 3),
        ride_status=ride.status,
        ack_status=unlock.ack_status,
        ghost=ride.status == "failed" and state.relocked,
        sent_s=since_request(unlock.delivered_at),
        open_s=since_request(opened_at),
        ack_s=since_request(unlock.acked_at),
    )


async def measure(
    api: httpx.AsyncClient,
    bike_code: str,
    condition: Condition,
    trial: int,
    shape: Shape,
    rng: random.Random,
) -> tuple[int, Row]:
    """Unlock the bike once and return the ride's ID and what happened."""
    variant = VARIANTS[condition.variant]
    await wait_until_ready(bike_code, condition.ready_timeout)
    delay = rng.uniform(0, max(variant.poll_seconds or 0, MIN_DELAY_SPREAD_SECONDS))
    await asyncio.sleep(delay)

    outage = condition.profile == "outage"
    outage_s = rng.uniform(*OUTAGE_SECONDS) if outage else None
    # The rider scans at a random point of the outage.
    before_s = rng.uniform(0, outage_s) if outage_s is not None else 0
    restored_s = None
    try:
        if outage:
            await asyncio.to_thread(shape, "outage")
            await asyncio.sleep(before_s)
        requested = time.monotonic()
        response = await api.post("/rides/unlock", json={"bike_qr": f"BIKE-{bike_code}"})
        response.raise_for_status()
        ride_id: int = response.json()["id"]
        if outage_s is not None:
            await asyncio.sleep(max(0, outage_s - before_s - (time.monotonic() - requested)))
    finally:
        if outage:
            await asyncio.to_thread(shape, base_profile(condition.profile))
    if outage:
        restored_s = time.monotonic() - requested

    timeout = condition.ttl_s + condition.grace_s + 30
    state = await watch(ride_id, timeout, lambda s: s.ride.status != "pending_unlock")
    if state.ride.status == "pending_unlock":
        raise TimeoutError(f"ride {ride_id} was still pending after {timeout} s")
    state = await watch(ride_id, variant.settle_seconds, lambda s: settled(s, variant))
    return ride_id, to_row(condition, trial, state, delay, outage_s, restored_s)


async def free_spot(bike_code: str) -> str:
    async with SessionLocal() as session:
        bike_id = (await session.scalars(select(Bike.id).where(Bike.lock_id == bike_code))).one()
        return (
            await session.scalars(
                select(Spot.qr_code)
                .where(or_(Spot.occupied_by_bike_id.is_(None), Spot.occupied_by_bike_id == bike_id))
                .order_by(Spot.id)
                .limit(1)
            )
        ).one()


async def lock_again(api: httpx.AsyncClient, bike_code: str, ride_id: int, condition: Condition) -> None:
    """Park the bike if it opened, then wait until it is ready for the next unlock."""
    if (await snapshot(ride_id)).ride.status == "active":
        spot = await free_spot(bike_code)
        for _ in range(PARK_ATTEMPTS):
            response = await api.post(f"/rides/{ride_id}/park", json={"spot_qr": spot})
            response.raise_for_status()
            # Past this, an unanswered park has been dropped and can be asked for again.
            timeout = condition.ttl_s + condition.grace_s + 3
            if (await watch(ride_id, timeout, lambda s: s.ride.status == "ended")).ride.status == "ended":
                break
        else:
            raise TimeoutError(f"ride {ride_id} could not be parked in {PARK_ATTEMPTS} attempts")
    await wait_until_ready(bike_code, condition.ready_timeout)


def read_rows(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open(newline="") as file:
        reader = csv.DictReader(file)
        if reader.fieldnames != FIELDS:
            raise SystemExit(f"{path} has different columns; choose another --out")
        return list(reader)


def recorded(path: Path) -> Counter[tuple[str, str, int]]:
    """How many runs the file already holds for each variant, profile and expiry."""
    return Counter((row["variant"], row["profile"], int(row["ttl_s"])) for row in read_rows(path))


def append_row(path: Path, row: Row) -> None:
    new = not path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", newline="") as file:
        writer = csv.DictWriter(file, FIELDS)
        if new:
            writer.writeheader()
        writer.writerow(asdict(row))
