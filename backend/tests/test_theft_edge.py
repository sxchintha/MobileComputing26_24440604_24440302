"""Stage 4 of theft detection: edge detection on the bike, siren, alerts, freeze and contact lost."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select, update

from app.alerts import CONTACT_LOST_SECONDS
from app.db import SessionLocal
from app.models import Alert, AlertPosition, Bike, Spot
from app.mqtt import Inbox
from app.reconcile import sweep
from bike_simulator import sensors
from bike_simulator.bike import Bike as SimulatedBike
from bike_simulator.siren import Siren, SirenLimits
from bike_simulator.theft import TheftUnit
from protocol.bodies import AckStatus, AlertAckBody, AlertBody, AlertType, AlertUpdateBody
from protocol.envelope import Envelope, MessageType, decode, derive_bike_token, encode
from tests.conftest import auth_headers
from tests.test_bike import KEY, ack_of, command, handle
from tests.test_mqtt import from_bike
from tests.test_unlock import RICH, unlock
from theft_detection.detector import Config, Rule

SCENARIOS = Path(__file__).resolve().parents[2] / "experiments" / "data" / "exp2" / "scenarios"
HOME = (6.90229808309589, 79.8611393067421)  # Spot 1, where B001 is seeded
NOW = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)


@pytest.fixture
def bike(tmp_path: Path) -> SimulatedBike:
    return SimulatedBike("B001", KEY, tmp_path / "B001.json")


def theft_body(**overrides) -> AlertBody:
    values = dict(alert_type=AlertType.MOTION_THEFT, detected_at=1_797_000_000_000, decided_on="edge", rule="fusion",
                  lat=HOME[0], lon=HOME[1], distance_m=12.0, siren_on=True)
    return AlertBody(**(values | overrides))


def replay(unit: TheftUnit) -> None:
    """The whole scenario at once; the siren's wall clock follows scenario time."""
    assert unit.scenario is not None
    for sample in unit.scenario.samples:
        unit.on_sample(sample, sample.t)
        unit.tick(sample.t)


# --- siren ----------------------------------------------------------------------------------------


def test_siren_stops_itself_after_the_on_time_limit():
    siren = Siren(SirenLimits(max_on_s=60))
    assert siren.start(0, "test")
    siren.tick(59, 1)
    assert siren.on
    siren.tick(60, 1)
    assert not siren.on


def test_siren_cooldown_and_hourly_cap():
    siren = Siren(SirenLimits(max_on_s=10, cooldown_s=30, max_starts_per_hour=2))
    assert siren.start(0, "a")
    siren.stop(5, "a")
    assert not siren.start(20, "b")  # cooling down
    assert siren.start(40, "b")
    siren.stop(41, "b")
    assert not siren.start(100, "c")  # two starts this hour
    assert siren.start(3700, "c")  # the first start is an hour old


def test_tampered_siren_never_sounds():
    siren = Siren(tampered=True)
    assert not siren.start(0, "theft")
    assert not siren.chirp(0)
    assert siren.health == "tampered"


def test_siren_drains_the_battery_faster_than_idle():
    idle, sounding = Siren(), Siren()
    sounding.start(0, "test")
    for t in range(1, 50):
        idle.tick(t, 1)
        sounding.tick(t, 1)
    assert sounding.battery_pct < idle.battery_pct < 100


# --- the bike's alert queue and freeze ------------------------------------------------------------


def test_alert_freezes_the_bike_and_survives_a_reboot(bike, tmp_path):
    message = bike.raise_alert(theft_body())
    assert bike.state.frozen
    rebooted = SimulatedBike("B001", KEY, tmp_path / "B001.json")
    assert rebooted.state.frozen
    assert [m.seq for m in rebooted.pending_alert_messages()] == [message.seq]


def test_frozen_bike_refuses_unlock_but_can_lock(bike):
    bike.raise_alert(theft_body())
    assert ack_of(handle(bike, command(MessageType.UNLOCK))).status == AckStatus.REJECTED_FROZEN
    assert ack_of(handle(bike, command(MessageType.LOCK))).status == AckStatus.OK


def alert_ack_for(seq: int, key: str | None = KEY) -> Envelope:
    ack = command(MessageType.ALERT_ACK, key=None)
    ack = ack.model_copy(update={"body": AlertAckBody(alert_seq=seq, alert_id=7).model_dump()})
    from protocol.envelope import sign

    return ack if key is None else sign(ack, key)


def test_alert_ack_stops_the_resends(bike):
    message = bike.raise_alert(theft_body())
    assert message.seq is not None
    assert handle(bike, alert_ack_for(message.seq, key="wrong")) == []
    assert bike.pending_alert_messages()  # a forged ack changes nothing
    assert handle(bike, alert_ack_for(message.seq)) == []
    assert bike.pending_alert_messages() == []
    assert bike.state.frozen  # acknowledged, still frozen until an operator acts


def test_heartbeat_carries_health_only_with_theft_detection(bike):
    assert "siren_health" not in bike.heartbeat_message().body
    bike.theft_enabled = True
    body = bike.heartbeat_message().body
    assert (body["siren_health"], body["battery_pct"], body["frozen"]) == ("ok", 100, False)


# --- edge detection replaying a scenario ----------------------------------------------------------


@pytest.mark.parametrize(("name", "is_theft"), [("theft", True), ("drift", False), ("knock", False), ("jump", False)])
def test_edge_detection_on_replayed_scenarios(bike, name, is_theft):
    unit = TheftUnit(bike, Config(rule=Rule.FUSION), HOME, sensors.load(name, SCENARIOS, HOME))
    replay(unit)
    assert bike.state.frozen is is_theft
    assert len(bike.pending_alert_messages()) == (1 if is_theft else 0)
    if is_theft:
        [alert] = bike.pending_alert_messages()
        body = AlertBody.model_validate(alert.body)
        assert body.siren_on and body.decided_on == "edge" and body.alert_type == AlertType.MOTION_THEFT
        assert bike.siren.chirps == 1
        assert bike.updates  # tracking positions after the theft


def test_scenario_is_moved_to_the_bikes_spot():
    scenario = sensors.load("theft", SCENARIOS, HOME)
    first = scenario.samples[0].fix
    assert first is not None
    assert abs(first.lat - HOME[0]) < 0.0002 and abs(first.lon - HOME[1]) < 0.0002
    assert scenario.theft_start is not None


def test_frozen_bike_does_not_decide_again_after_a_reboot(bike, tmp_path):
    bike.raise_alert(theft_body())
    unit = TheftUnit(SimulatedBike("B001", KEY, tmp_path / "B001.json"), Config(), HOME, sensors.load("theft", SCENARIOS, HOME))
    replay(unit)
    assert len(unit.bike.pending_alert_messages()) == 1


# --- backend --------------------------------------------------------------------------------------


async def send_alert(inbox: Inbox, body: AlertBody, seq: int = 900) -> list[Envelope]:
    replies: list[Envelope] = []

    async def reply(envelope: Envelope) -> None:
        replies.append(envelope)

    assert await inbox.handle("bikes/B001/alert", from_bike(MessageType.ALERT, body.model_dump(mode="json"), seq=seq), reply)
    return replies


async def bike_row() -> Bike:
    async with SessionLocal() as session:
        return await session.scalar(select(Bike).where(Bike.lock_id == "B001"))


async def test_alert_is_stored_freezes_the_bike_and_is_acknowledged():
    replies = await send_alert(Inbox(), theft_body())
    async with SessionLocal() as session:
        [alert] = (await session.scalars(select(Alert))).all()
        spot = await session.scalar(select(Spot).where(Spot.qr_code == "SPOT-001"))
    assert (alert.type, alert.status, alert.decided_on, alert.seq) == ("motion_theft", "open", "edge", 900)
    assert (await bike_row()).status == "frozen"
    assert spot.occupied_by_bike_id is None  # the stolen bike no longer holds its spot
    [ack] = replies
    assert ack.type == MessageType.ALERT_ACK
    assert AlertAckBody.model_validate(ack.body) == AlertAckBody(alert_seq=900, alert_id=alert.id)


async def test_resent_alert_is_stored_once_and_acknowledged_again():
    inbox = Inbox()
    first = await send_alert(inbox, theft_body())
    again = await send_alert(inbox, theft_body())
    async with SessionLocal() as session:
        assert len((await session.scalars(select(Alert))).all()) == 1
    assert AlertAckBody.model_validate(first[0].body) == AlertAckBody.model_validate(again[0].body)


async def test_alert_ack_is_accepted_by_the_bike(bike):
    message = bike.raise_alert(theft_body())
    assert message.seq is not None
    [ack] = await send_alert(Inbox(), theft_body(), seq=message.seq)
    bike.handle_command(encode(ack))
    assert bike.pending_alert_messages() == []


async def test_tracking_updates_are_stored():
    inbox = Inbox()
    await send_alert(inbox, theft_body())
    update_body = AlertUpdateBody(alert_seq=900, t=1_797_000_005_000, lat=HOME[0] + 0.001, lon=HOME[1], speed_mps=1.2, siren_on=False)
    assert await inbox.handle("bikes/B001/alert", from_bike(MessageType.ALERT_UPDATE, update_body.model_dump(mode="json")))
    async with SessionLocal() as session:
        positions = (await session.scalars(select(AlertPosition).order_by(AlertPosition.t))).all()
        alert = await session.scalar(select(Alert))
    assert len(positions) == 2
    assert alert.siren_on is False
    assert (await bike_row()).last_lat == pytest.approx(HOME[0] + 0.001)


async def test_frozen_bike_is_refused_by_the_unlock_api(client):
    await send_alert(Inbox(), theft_body())
    resp = await unlock(client, await auth_headers(client, RICH))
    assert resp.status_code == 409 and resp.json()["detail"] == "bike_unavailable"


async def test_polling_bike_gets_its_alert_ack_in_the_response(client):
    body = from_bike(MessageType.ALERT, theft_body().model_dump(mode="json"), seq=901)
    resp = await client.post("/bikes/B001/alerts", content=body, headers={"Authorization": f"Bearer {derive_bike_token(KEY)}"})
    assert resp.status_code == 200
    [reply] = resp.json()["replies"]
    import json

    assert decode(json.dumps(reply).encode()).type == MessageType.ALERT_ACK


async def test_alert_with_bad_signature_is_refused():
    payload = from_bike(MessageType.ALERT, theft_body().model_dump(mode="json"), signed_with="not-the-key")
    assert not await Inbox().handle("bikes/B001/alert", payload)


async def test_heartbeat_updates_health():
    inbox = Inbox()
    body = {"lock_state": "locked", "last_cmd_msg_id": None, "session_id": "s1", "siren_health": "tampered", "battery_pct": 41, "frozen": False}
    assert await inbox.handle("bikes/B001/status", from_bike(MessageType.HEARTBEAT, body))
    bike = await bike_row()
    assert (bike.siren_health, bike.battery_pct) == ("tampered", 41)
    assert bike.last_heartbeat_at is not None


async def test_contact_lost_is_raised_once_and_closed_by_the_next_heartbeat():
    async with SessionLocal() as session:
        await session.execute(update(Bike).where(Bike.lock_id == "B001").values(last_heartbeat_at=NOW - timedelta(seconds=CONTACT_LOST_SECONDS + 5)))
        await session.commit()
    await sweep(NOW)
    await sweep(NOW + timedelta(seconds=1))
    async with SessionLocal() as session:
        [alert] = (await session.scalars(select(Alert).where(Alert.type == "contact_lost"))).all()
    assert (alert.status, alert.decided_on) == ("open", "backend")
    body = {"lock_state": "locked", "last_cmd_msg_id": None, "session_id": "s1", "siren_health": "ok", "battery_pct": 90, "frozen": False}
    await Inbox().handle("bikes/B001/status", from_bike(MessageType.HEARTBEAT, body))
    async with SessionLocal() as session:
        alert = await session.get_one(Alert, alert.id)
    assert alert.status == "resolved"


async def test_bikes_without_theft_detection_never_lose_contact():
    await sweep(NOW)
    async with SessionLocal() as session:
        assert (await session.scalars(select(Alert))).all() == []
