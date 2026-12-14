"""Stage 6 of theft detection: cloud mode. The bike streams samples; the backend runs the same detector."""

from pathlib import Path

import pytest
from sqlalchemy import select, update

from app.commands import build_envelope
from app.db import SessionLocal
from app.models import Alert, AlertPosition, Bike, Command
from app.mqtt import Inbox
from bike_simulator import sensors
from bike_simulator.bike import Bike as SimulatedBike
from bike_simulator.theft import TheftUnit
from protocol.bodies import AckStatus, MotionTelemetryBody
from protocol.envelope import MessageType, derive_bike_token, encode
from tests.test_bike import KEY, ack_of
from tests.test_mqtt import from_bike
from tests.test_theft_edge import HOME, SCENARIOS, bike_row
from tests.test_theft_operator import deliver, operator_headers
from theft_detection.detector import Config, Mode, Rule


@pytest.fixture
def bike(tmp_path: Path) -> SimulatedBike:
    return SimulatedBike("B001", KEY, tmp_path / "B001.json")


def cloud_unit(bike: SimulatedBike, name: str) -> TheftUnit:
    return TheftUnit(bike, Config(rule=Rule.FUSION), HOME, sensors.load(name, SCENARIOS, HOME), mode="cloud")


async def stream(unit: TheftUnit, inbox: Inbox, until: float | None = None) -> None:
    """Replay the scenario on the bike and hand each telemetry batch to the backend, once a scenario second."""
    assert unit.scenario is not None
    for sample in unit.scenario.samples:
        if until is not None and sample.t > until:
            break
        unit.on_sample(sample, sample.t)
        unit.tick(sample.t)
        for message in unit.bike.take_updates():
            assert await inbox.handle("bikes/B001/telemetry", encode(message))


async def alerts() -> list[Alert]:
    async with SessionLocal() as session:
        return list((await session.scalars(select(Alert).order_by(Alert.id))).all())


def test_cloud_bike_streams_and_does_not_decide(bike):
    unit = cloud_unit(bike, "theft")
    for sample in unit.scenario.samples:
        unit.on_sample(sample, sample.t)
        unit.tick(sample.t)
    messages = bike.take_updates()
    assert messages and {m.type for m in messages} == {MessageType.MOTION_TELEMETRY}
    assert not bike.state.frozen and not bike.siren.on and bike.pending_alert_messages() == []
    body = MotionTelemetryBody.model_validate(messages[0].body)
    assert body.rule == "fusion" and len(body.samples[0]) == 5


async def test_backend_decides_theft_and_sends_siren_on(bike):
    await stream(cloud_unit(bike, "theft"), Inbox())
    [alert] = await alerts()
    assert (alert.type, alert.decided_on, alert.rule, alert.seq) == ("motion_theft", "cloud", "fusion", None)
    row = await bike_row()
    assert (row.status, row.detection_mode) == ("frozen", "cloud")
    async with SessionLocal() as session:
        [siren_on] = (await session.scalars(select(Command))).all()
    assert (siren_on.type, siren_on.alert_id) == ("SIREN_ON", alert.id)


async def test_benign_scenarios_raise_nothing_in_the_cloud(bike):
    for name in ("drift", "knock", "jump"):
        await stream(cloud_unit(bike, name), Inbox())
    assert await alerts() == []
    assert (await bike_row()).status == "available"


async def test_siren_on_from_the_backend_freezes_the_bike(bike):
    unit = cloud_unit(bike, "theft")
    await stream(unit, Inbox())
    async with SessionLocal() as session:
        command = await session.scalar(select(Command))
    [ack, *_] = bike.handle_command(encode(build_envelope(command, "B001")))
    assert ack_of([ack]).status == AckStatus.OK
    assert bike.siren.on and bike.state.frozen and bike.state.open_alert_id == command.alert_id
    assert ("theft", pytest.approx(unit.t_now)) in unit.events


async def test_stream_tracks_the_bike_while_the_alert_is_open(bike):
    await stream(cloud_unit(bike, "theft"), Inbox())
    async with SessionLocal() as session:
        positions = (await session.scalars(select(AlertPosition))).all()
    assert len(positions) >= 2  # the decision fix, then tracking from the rest of the stream


async def test_resolved_cloud_alert_unfreezes_and_rearms(client, bike):
    inbox = Inbox()
    unit = cloud_unit(bike, "theft")
    await stream(unit, inbox)
    await deliver(bike)  # SIREN_ON
    [alert] = await alerts()
    await client.post(f"/alerts/{alert.id}/resolve", headers=await operator_headers(client))
    await deliver(bike)  # RELEASE
    assert not bike.state.frozen and (await bike_row()).status == "available"
    # The next batch re-arms the backend's detector for this bike.
    unit.on_sample(unit.scenario.samples[-1], unit.t_now + 1)
    unit.tick(unit.t_now + 1)
    for message in bike.take_updates():
        await inbox.handle("bikes/B001/telemetry", encode(message))
    assert inbox.cloud.watches["B001"].state.mode == Mode.PARKED_IDLE


async def test_in_ride_telemetry_is_ignored_by_the_parked_detector(bike):
    async with SessionLocal() as session:
        await session.execute(update(Bike).where(Bike.lock_id == "B001").values(status="in_ride"))
        await session.commit()
    await stream(cloud_unit(bike, "theft"), Inbox())
    assert await alerts() == []


async def test_polling_bike_posts_telemetry(client):
    body = MotionTelemetryBody(rule="fusion", samples=[[1.0, HOME[0], HOME[1], 0.0, 0.05]]).model_dump(mode="json")
    resp = await client.post("/bikes/B001/telemetry", content=from_bike(MessageType.MOTION_TELEMETRY, body),
                             headers={"Authorization": f"Bearer {derive_bike_token(KEY)}"})
    assert resp.status_code == 204


async def test_forged_telemetry_is_refused():
    body = MotionTelemetryBody(rule="fusion", samples=[[1.0, HOME[0], HOME[1], 0.0, 0.05]]).model_dump(mode="json")
    assert not await Inbox().handle("bikes/B001/telemetry", from_bike(MessageType.MOTION_TELEMETRY, body, signed_with="x"))
