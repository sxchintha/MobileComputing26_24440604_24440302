"""Stage 8 of theft detection: leaving the service area during a ride."""

from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import Alert, Command, Ride
from app.mqtt import Inbox
from app.seed import service_area
from bike_simulator import sensors
from bike_simulator.bike import Bike as SimulatedBike
from bike_simulator.theft import TheftUnit
from protocol.bodies import AlertType, LockState
from protocol.envelope import MessageType, encode, sign
from tests.conftest import auth_headers
from tests.test_bike import KEY, ack_of, command
from tests.test_theft_edge import HOME, SCENARIOS, bike_row
from tests.test_theft_operator import deliver
from tests.test_unlock import BROKE, RICH, unlock
from theft_detection.detector import Config, Mode, Rule

AREA = tuple((lat, lon) for lat, lon in service_area())
CENTRE = (sum(p[0] for p in AREA) / len(AREA), sum(p[1] for p in AREA) / len(AREA))


@pytest.fixture
def bike(tmp_path: Path) -> SimulatedBike:
    return SimulatedBike("B001", KEY, tmp_path / "B001.json")


def ride_unit(bike: SimulatedBike, name: str, mode: str = "edge") -> TheftUnit:
    scenario = sensors.load(name, SCENARIOS, HOME, CENTRE)
    return TheftUnit(bike, Config(rule=Rule.FUSION, service_area=AREA), HOME, scenario, mode=mode)


def start_ride(bike: SimulatedBike, ride_id: int = 5) -> None:
    message = command(MessageType.UNLOCK).model_copy(update={"body": {"ride_id": ride_id}})
    bike.handle_command(encode(sign(message, KEY)))


def ride(unit: TheftUnit) -> None:
    for sample in unit.scenario.samples:
        unit.on_sample(sample, sample.t)
        unit.tick(sample.t)


def kinds(unit: TheftUnit) -> list[str]:
    return [name for name, _ in unit.events]


def test_ride_out_escalates_in_order_and_locks_only_when_stopped(bike):
    unit = ride_unit(bike, "ride_out")
    start_ride(bike)
    assert unit.state.mode == Mode.IN_RIDE
    ride(unit)
    assert kinds(unit) == ["ride_warning", "ride_chirp", "ride_siren", "lock_pending", "lock_now"]
    lock_t = dict(unit.events)["lock_now"]
    still = [s for s in unit.scenario.samples if lock_t - 10 <= s.t <= lock_t and s.fix]
    assert all((s.fix.speed_mps or 0) < 0.5 for s in still)  # never closed while moving
    assert bike.state.lock_state == LockState.LOCKED and bike.state.frozen


def test_ride_warning_alert_does_not_freeze(bike):
    unit = ride_unit(bike, "ride_out")
    start_ride(bike, ride_id=9)
    for sample in unit.scenario.samples:
        unit.on_sample(sample, sample.t)
        if "ride_warning" in kinds(unit):
            break
    [alert] = bike.pending_alert_messages()
    assert alert.body["alert_type"] == AlertType.GEOFENCE_EXIT_RIDE and alert.body["ride_id"] == 9
    assert not bike.state.frozen and bike.state.lock_state == LockState.UNLOCKED


def test_ride_inside_raises_nothing(bike):
    unit = ride_unit(bike, "ride_in")
    start_ride(bike)
    ride(unit)
    assert kinds(unit) == [] and bike.pending_alert_messages() == []


def test_cloud_bike_still_escalates_on_its_own_in_a_ride(bike):
    unit = ride_unit(bike, "ride_out", mode="cloud")
    start_ride(bike)
    ride(unit)
    assert kinds(unit)[-1] == "lock_now"


def test_parked_bike_refuses_lock_when_stopped(bike):
    ride_unit(bike, "ride_out")
    assert ack_of(bike.handle_command(encode(command(MessageType.LOCK_WHEN_STOPPED)))).status == "rejected"


async def test_backend_ends_the_ride_for_the_system(client, bike):
    unit = ride_unit(bike, "ride_out")
    headers = await auth_headers(client, RICH)
    resp = await unlock(client, headers)
    assert resp.status_code == 201
    await deliver(bike)  # UNLOCK: the ride starts on the bike and in the database
    assert unit.state.mode == Mode.IN_RIDE
    inbox = Inbox()
    for sample in unit.scenario.samples:
        unit.on_sample(sample, sample.t)
        for message in bike.pending_alert_messages():
            replies = []

            async def reply(envelope, replies=replies):
                replies.append(envelope)

            await inbox.handle("bikes/B001/alert", encode(message), reply)
            for envelope in replies:
                bike.handle_command(encode(envelope))
        for message in bike.take_updates():
            topic = "bikes/B001/alert" if message.type == MessageType.ALERT_UPDATE else "bikes/B001/status"
            await inbox.handle(topic, encode(message))
        await deliver(bike)  # LOCK_WHEN_STOPPED, once the siren update arrives
    async with SessionLocal() as session:
        ended = await session.scalar(select(Ride))
        alert = await session.scalar(select(Alert))
        lws = await session.scalar(select(Command).where(Command.type == "LOCK_WHEN_STOPPED"))
    assert (ended.status, ended.end_reason, ended.flagged_for_review) == ("ended", "system_theft", True)
    assert ended.fare_cents is not None
    assert (alert.type, alert.ride_id, alert.siren_on) == ("geofence_exit_ride", ended.id, True)
    assert lws is not None and lws.ack_status == "ok"
    assert (await bike_row()).status == "frozen"
    # The rider app reads why the ride ended (TD-110).
    assert (await client.get("/rides/current", headers=headers)).json() is None
    seen = (await client.get(f"/rides/{ended.id}", headers=headers)).json()
    assert (seen["end_reason"], seen["flagged_for_review"]) == ("system_theft", True)


async def test_rider_cannot_read_another_riders_ride(client):
    resp = await unlock(client, await auth_headers(client, RICH))
    other = await auth_headers(client, BROKE)
    seen = await client.get(f"/rides/{resp.json()['id']}", headers=other)
    assert (seen.status_code, seen.json()["detail"]) == (404, "ride_not_found")
    assert (await client.get("/rides/999999", headers=other)).status_code == 404
