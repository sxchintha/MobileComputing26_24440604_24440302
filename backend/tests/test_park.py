import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import select, update

from app.commands import to_ms
from app.config import settings
from app.db import SessionLocal
from app.models import Bike, Command, Plan, Spot, User, UserPackage, WalletTransaction
from app.mqtt import Inbox, run_bridge
from app.reconcile import sweep
from bike_simulator.bike import Bike as SimulatedBike
from bike_simulator.connection import Broker, run
from protocol.envelope import MessageType
from tests.conftest import auth_headers
from tests.test_bike import BIKE, BIKE_KEY, next_status, observer, stop  # noqa: F401  (observer is a fixture)
from tests.test_mqtt import after_deadline, bike_and_ride, commands, from_bike, state_body
from tests.test_unlock import BROKE, RICH, unlock

STARTED = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
LOCKED = STARTED + timedelta(seconds=90)  # two started minutes
PER_RIDE_FARE = 5_000 + 2 * 500
EMPTY = "SPOT-021"
OTHER_EMPTY = "SPOT-022"


class Riding(NamedTuple):
    headers: dict[str, str]
    ride_id: int


@pytest.fixture(autouse=True)
def no_distance_check(monkeypatch):
    monkeypatch.setattr(settings, "park_radius_m", None)


async def ack(command: Command, state: str, status: str = "ok", at: datetime = LOCKED, bike: str = "B001") -> None:
    body = {"cmd_msg_id": str(command.cmd_id), "status": status, "lock_ts": to_ms(at), "state": state}
    await Inbox().handle(f"bikes/{bike}/ack", from_bike(MessageType.ACK, body, bike=bike))


async def start_riding(client: AsyncClient, email: str, bike: str) -> Riding:
    headers = await auth_headers(client, email)
    ride_id = (await unlock(client, headers, f"BIKE-{bike}")).json()["id"]
    await ack((await commands("UNLOCK"))[-1], "unlocked", at=STARTED, bike=bike)
    return Riding(headers, ride_id)


@pytest.fixture
async def riding(client: AsyncClient) -> Riding:
    return await start_riding(client, RICH, "B001")


async def park(client: AsyncClient, riding: Riding, spot: str = EMPTY) -> Response:
    return await client.post(f"/rides/{riding.ride_id}/park", json={"spot_qr": spot}, headers=riding.headers)


async def lock_command() -> Command:
    return (await commands("LOCK"))[-1]


async def occupant(spot: str) -> int | None:
    async with SessionLocal() as s:
        return (await s.scalars(select(Spot.occupied_by_bike_id).where(Spot.qr_code == spot))).one()


async def set_occupant(spot: str, bike_id: int | None) -> None:
    async with SessionLocal() as s:
        await s.execute(update(Spot).where(Spot.qr_code == spot).values(occupied_by_bike_id=bike_id))
        await s.commit()


async def set_wallet(email: str, cents: int) -> None:
    async with SessionLocal() as s:
        await s.execute(update(User).where(User.email == email).values(wallet_cents=cents))
        await s.commit()


async def wallet_and_charges(email: str) -> tuple[int, list[int]]:
    async with SessionLocal() as s:
        user = (await s.scalars(select(User).where(User.email == email))).one()
        charges = await s.scalars(select(WalletTransaction.amount_cents).where(WalletTransaction.user_id == user.id))
        return user.wallet_cents, list(charges)


async def test_starting_a_ride_frees_the_bikes_spot(riding):
    assert await occupant("SPOT-001") is None


async def test_park_holds_the_spot_and_queues_a_lock(client, riding):
    response = await park(client, riding)

    assert (response.status_code, response.json()["status"]) == (202, "active")
    bike, ride = await bike_and_ride(riding.ride_id)
    command = await lock_command()
    assert (command.ride_id, bike.status) == (ride.id, "in_ride")
    assert await occupant(EMPTY) == bike.id


async def test_lock_ack_ends_the_ride_and_charges_the_fare(client, riding):
    await park(client, riding)

    await ack(await lock_command(), "locked")

    bike, ride = await bike_and_ride(riding.ride_id)
    assert (ride.status, ride.ended_at, ride.fare_cents) == ("ended", LOCKED, PER_RIDE_FARE)
    assert (bike.status, bike.lock_state) == ("available", "locked")
    assert await occupant(EMPTY) == bike.id
    assert await wallet_and_charges(RICH) == (100_000 - PER_RIDE_FARE, [-PER_RIDE_FARE])
    assert (await client.get("/rides/current", headers=riding.headers)).json() is None


async def test_pass_holder_rides_free(client):
    async with SessionLocal() as s:
        user = (await s.scalars(select(User).where(User.email == BROKE))).one()
        plan = (await s.scalars(select(Plan).where(Plan.name == "Day pass"))).one()
        now = datetime.now(UTC)
        s.add(UserPackage(user_id=user.id, plan_id=plan.id, starts_at=now, ends_at=now + timedelta(days=1)))
        await s.commit()
    riding = await start_riding(client, BROKE, "B001")
    await park(client, riding)

    await ack(await lock_command(), "locked")

    assert (await bike_and_ride(riding.ride_id))[1].fare_cents == 0
    assert await wallet_and_charges(BROKE) == (0, [])


async def test_fare_takes_no_more_than_the_wallet_holds(client, riding):
    await set_wallet(RICH, 100)
    await park(client, riding)

    await ack(await lock_command(), "locked")

    assert (await bike_and_ride(riding.ride_id))[1].fare_cents == PER_RIDE_FARE
    assert await wallet_and_charges(RICH) == (0, [-100])


@pytest.mark.parametrize(
    ("spot", "status", "reason"), [("SPOT-002", 409, "spot_occupied"), ("SPOT-999", 404, "spot_not_found")]
)
async def test_unusable_spot_is_refused(client, riding, spot, status, reason):
    response = await park(client, riding, spot)

    assert (response.status_code, response.json()["detail"]) == (status, reason)
    assert await commands("LOCK") == []


async def test_only_the_riders_own_active_ride_can_be_parked(client):
    headers = await auth_headers(client, RICH)
    pending = Riding(headers, (await unlock(client, headers)).json()["id"])
    stranger = Riding(await auth_headers(client, BROKE), pending.ride_id)

    assert (await park(client, pending)).json()["detail"] == "ride_not_active"
    assert (await park(client, stranger)).json()["detail"] == "ride_not_found"
    assert (await park(client, Riding(headers, 999))).status_code == 404


async def test_two_riders_cannot_hold_the_same_spot(client, riding):
    await set_wallet(BROKE, 100_000)
    other = await start_riding(client, BROKE, "B002")

    responses = await asyncio.gather(park(client, riding), park(client, other))

    assert sorted(r.status_code for r in responses) == [202, 409]
    assert len(await commands("LOCK")) == 1


async def test_repeating_a_waiting_request_sends_nothing_new(client, riding):
    await park(client, riding)

    assert (await park(client, riding)).status_code == 202
    assert (await park(client, riding, OTHER_EMPTY)).json()["detail"] == "park_in_progress"
    assert len(await commands("LOCK")) == 1


async def test_unanswered_park_frees_the_spot_after_the_grace_period(client, riding):
    await park(client, riding)

    await sweep(datetime.now(UTC) + timedelta(seconds=settings.command_ttl_seconds))
    assert await occupant(EMPTY) is not None
    await sweep(after_deadline())

    assert await occupant(EMPTY) is None
    assert (await bike_and_ride(riding.ride_id))[1].status == "active"
    assert (await park(client, riding, OTHER_EMPTY)).status_code == 202


async def test_rejected_lock_frees_the_spot_at_once(client, riding):
    await park(client, riding)

    await ack(await lock_command(), "unlocked", status="expired")

    assert await occupant(EMPTY) is None
    assert (await bike_and_ride(riding.ride_id))[1].status == "active"


async def test_late_rejection_of_an_old_request_keeps_the_new_hold(client, riding):
    await park(client, riding)
    old = await lock_command()
    await sweep(after_deadline())
    await park(client, riding, OTHER_EMPTY)

    await ack(old, "unlocked", status="expired")

    assert await occupant(OTHER_EMPTY) is not None


async def test_late_lock_ends_the_ride_if_the_spot_is_still_free(client, riding):
    await park(client, riding)
    await sweep(after_deadline())

    await ack(await lock_command(), "locked")

    bike, ride = await bike_and_ride(riding.ride_id)
    assert (ride.status, bike.status) == ("ended", "available")
    assert await occupant(EMPTY) == bike.id


async def test_late_lock_at_a_taken_spot_puts_the_bike_in_maintenance(client, riding):
    await park(client, riding)
    await sweep(after_deadline())
    other_bike = (await bike_and_ride(riding.ride_id))[0].id + 1
    await set_occupant("SPOT-002", None)
    await set_occupant(EMPTY, other_bike)

    await ack(await lock_command(), "locked")

    bike, ride = await bike_and_ride(riding.ride_id)
    assert (ride.status, ride.end_spot_id, bike.status) == ("ended", None, "maintenance")
    assert await occupant(EMPTY) == other_bike


async def test_state_report_ends_a_ride_whose_lock_ack_was_lost(client, riding):
    await park(client, riding)
    unrelated = (await commands("UNLOCK"))[-1]
    inbox = Inbox()

    await inbox.handle("bikes/B001/status", from_bike(MessageType.STATE, state_body("locked", unrelated)))
    assert (await bike_and_ride(riding.ride_id))[1].status == "active"
    await inbox.handle("bikes/B001/status", from_bike(MessageType.STATE, state_body("locked", await lock_command())))

    assert (await bike_and_ride(riding.ride_id))[1].status == "ended"


async def test_distance_check_uses_the_bikes_position(client, riding, monkeypatch):
    monkeypatch.setattr(settings, "park_radius_m", 25.0)

    assert (await park(client, riding)).json()["detail"] == "too_far"
    assert (await park(client, riding, "SPOT-001")).status_code == 202


async def test_distance_check_needs_a_position(client, riding, monkeypatch):
    monkeypatch.setattr(settings, "park_radius_m", 25.0)
    async with SessionLocal() as s:
        await s.execute(update(Bike).values(last_lat=None, last_lon=None))
        await s.commit()

    assert (await park(client, riding)).json()["detail"] == "no_bike_position"


async def test_unlock_and_park_with_a_real_bike(client, observer, tmp_path):  # noqa: F811
    """Needs the Mosquitto container."""
    simulated = SimulatedBike(BIKE, BIKE_KEY, tmp_path / f"{uuid.uuid4()}.json")
    headers = await auth_headers(client, RICH)
    tasks = [asyncio.create_task(run_bridge(Inbox()))]

    async def current_ride() -> dict | None:
        return (await client.get("/rides/current", headers=headers)).json()

    try:
        async with asyncio.timeout(15):
            tasks.append(asyncio.create_task(run(simulated, Broker(settings.mqtt_host, settings.mqtt_port))))
            await next_status(observer, MessageType.STATE)
            riding = Riding(headers, (await unlock(client, headers, f"BIKE-{BIKE}")).json()["id"])
            while (await current_ride() or {}).get("status") != "active":
                await asyncio.sleep(0.05)
            assert (await park(client, riding)).status_code == 202
            while await current_ride() is not None:
                await asyncio.sleep(0.05)
        bike, ride = await bike_and_ride(riding.ride_id)
        assert (ride.status, bike.status, simulated.state.lock_state) == ("ended", "available", "locked")
        assert await occupant(EMPTY) == bike.id
    finally:
        for task in tasks:
            await stop(task)
