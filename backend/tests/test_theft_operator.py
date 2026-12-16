"""Stage 5 of theft detection: operator actions, delivered to the bike as signed commands."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select, update

from app.alerts import resend_operator_commands
from app.commands import build_envelope
from app.db import SessionLocal
from app.models import Alert, AuditLog, Bike, Command
from app.mqtt import Inbox, dispatch_pending
from app.routers.bikes import take_pending
from app.seed import OPERATOR_EMAIL, OPERATOR_PASSWORD
from bike_simulator.bike import Bike as SimulatedBike
from bike_simulator.theft import TheftUnit
from protocol.bodies import AckBody, AckStatus, LockState
from protocol.envelope import MessageType, decode, encode, sign
from tests.conftest import auth_headers
from tests.test_bike import KEY, ack_of, command
from tests.test_mqtt import Published
from tests.test_theft_edge import HOME, bike_row, send_alert, theft_body
from tests.test_unlock import RICH, unlock
from theft_detection.detector import Config, Mode, State


@pytest.fixture
def bike(tmp_path: Path) -> SimulatedBike:
    return SimulatedBike("B001", KEY, tmp_path / "B001.json")


async def operator_headers(client) -> dict[str, str]:
    resp = await client.post("/auth/login", json={"email": OPERATOR_EMAIL, "password": OPERATOR_PASSWORD})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['token']}"}


async def open_alert(bike: SimulatedBike | None = None) -> int:
    """An open theft alert on B001. With a simulated bike, the bike raised it and got its ALERT_ACK."""
    if bike is None:
        await send_alert(Inbox(), theft_body())
    else:
        message = bike.raise_alert(theft_body())
        [ack] = await send_alert(Inbox(), theft_body(), seq=message.seq)
        bike.handle_command(encode(ack))
    async with SessionLocal() as session:
        return await session.scalar(select(Alert.id))


async def commands_for_alert() -> list[Command]:
    async with SessionLocal() as session:
        return list((await session.scalars(select(Command).order_by(Command.issued_at))).all())


async def deliver(bike: SimulatedBike) -> list:
    """Hand every queued command to the simulated bike, as the outbox would, and apply its acks."""
    inbox = Inbox()
    replies = []
    for queued in await commands_for_alert():
        if queued.acked_at is not None:
            continue
        out = bike.handle_command(encode(build_envelope(queued, "B001")))
        for reply in out:
            topic = "bikes/B001/ack" if reply.type == MessageType.ACK else "bikes/B001/status"
            await inbox.handle(topic, encode(reply))
        replies.append(out)
    return replies


# --- access ------------------------------------------------------------------------------------------


async def test_alerts_need_the_operator_role(client):
    alert_id = await open_alert()
    rider = await auth_headers(client, RICH)
    assert (await client.post(f"/alerts/{alert_id}/silence")).status_code == 401
    assert (await client.post(f"/alerts/{alert_id}/silence", headers=rider)).status_code == 403
    assert (await client.get("/alerts", headers=rider)).status_code == 403


async def test_operator_lists_open_alerts(client):
    alert_id = await open_alert()
    resp = await client.get("/alerts", headers=await operator_headers(client))
    assert resp.status_code == 200
    [alert] = resp.json()
    assert (alert["id"], alert["bike"], alert["type"], alert["status"]) == (alert_id, "B001", "motion_theft", "open")


# --- actions -------------------------------------------------------------------------------------------


async def test_silence_queues_siren_off_and_is_audited(client):
    alert_id = await open_alert()
    resp = await client.post(f"/alerts/{alert_id}/silence", headers=await operator_headers(client))
    assert resp.status_code == 200 and resp.json()["status"] == "silenced"
    [queued] = await commands_for_alert()
    assert (queued.type, queued.alert_id) == ("SIREN_OFF", alert_id)
    assert (await bike_row()).status == "frozen"  # silenced, not released
    async with SessionLocal() as session:
        [entry] = (await session.scalars(select(AuditLog))).all()
    assert (entry.action, entry.alert_id) == ("silence", alert_id)


async def test_resolve_unfreezes_the_bike_once_it_acknowledges_the_release(client, bike):
    alert_id = await open_alert(bike)
    assert bike.state.open_alert_id == alert_id
    resp = await client.post(f"/alerts/{alert_id}/resolve", headers=await operator_headers(client))
    assert resp.json()["status"] == "resolved"
    assert (await bike_row()).status == "frozen"  # until the bike confirms

    [[ack, _state]] = await deliver(bike)
    assert AckBody.model_validate(ack.body).status == AckStatus.OK
    assert not bike.state.frozen and not bike.siren.on
    assert (await bike_row()).status == "available"
    assert (await unlock(client, await auth_headers(client, RICH))).status_code == 201


async def test_false_alarm_is_recorded_as_such(client, bike):
    alert_id = await open_alert(bike)
    resp = await client.post(f"/alerts/{alert_id}/false-alarm", headers=await operator_headers(client))
    assert resp.json()["status"] == "false_alarm"
    await deliver(bike)
    assert (await bike_row()).status == "available"


async def test_release_needs_a_reason_and_opens_the_lock(client, bike):
    alert_id = await open_alert(bike)
    headers = await operator_headers(client)
    assert (await client.post(f"/alerts/{alert_id}/release", json={}, headers=headers)).status_code == 422
    assert (await client.post(f"/alerts/{alert_id}/release", json={"reason": " "}, headers=headers)).status_code == 422

    resp = await client.post(f"/alerts/{alert_id}/release", json={"reason": "recovery team at the bike"}, headers=headers)
    assert resp.status_code == 200
    assert [c.type for c in await commands_for_alert()] == ["RELEASE", "UNLOCK"]
    await deliver(bike)
    assert bike.state.lock_state == LockState.UNLOCKED and not bike.state.frozen
    assert (await bike_row()).status == "maintenance"  # not rentable until serviced
    async with SessionLocal() as session:
        entry = await session.scalar(select(AuditLog))
    assert (entry.action, entry.reason) == ("release", "recovery team at the bike")


async def test_closed_or_missing_alerts_are_refused(client):
    alert_id = await open_alert()
    headers = await operator_headers(client)
    assert (await client.post(f"/alerts/{alert_id}/resolve", headers=headers)).status_code == 200
    assert (await client.post(f"/alerts/{alert_id}/silence", headers=headers)).status_code == 409
    assert (await client.post(f"/alerts/{alert_id}/resolve", headers=headers)).status_code == 409
    assert (await client.post("/alerts/9999/resolve", headers=headers)).status_code == 404


async def test_another_open_theft_alert_keeps_the_bike_frozen(client, bike):
    first = await open_alert(bike)
    await send_alert(Inbox(), theft_body(), seq=950)  # a second alert, e.g. raised by the backend
    await client.post(f"/alerts/{first}/resolve", headers=await operator_headers(client))
    await deliver(bike)
    assert (await bike_row()).status == "frozen"


# --- delivery ------------------------------------------------------------------------------------------


async def test_theft_commands_go_out_over_mqtt(client):
    alert_id = await open_alert()
    await client.post(f"/alerts/{alert_id}/silence", headers=await operator_headers(client))
    published = Published()
    await dispatch_pending(published)
    [(topic, message, qos)] = published
    assert (topic, message.type, qos) == ("bikes/B001/cmd", MessageType.SIREN_OFF, 1)
    assert message.body["alert_id"] == alert_id and message.sig


async def test_theft_commands_go_to_polling_bikes(client):
    async with SessionLocal() as session:
        await session.execute(update(Bike).where(Bike.lock_id == "B001").values(delivery_mode="poll"))
        await session.commit()
    alert_id = await open_alert()
    await client.post(f"/alerts/{alert_id}/resolve", headers=await operator_headers(client))
    [raw] = await take_pending("B001")
    assert decode(raw).type == MessageType.RELEASE


# --- on the bike ---------------------------------------------------------------------------------------


def test_siren_off_command_stops_the_siren(bike):
    bike.raise_alert(theft_body())
    bike.siren.start(0, "theft")
    assert ack_of(bike.handle_command(encode(command(MessageType.SIREN_OFF)))).status == AckStatus.OK
    assert not bike.siren.on and bike.state.frozen


def test_release_for_another_alert_is_refused(bike):
    bike.raise_alert(theft_body())
    bike.state.open_alert_id = 7
    message = command(MessageType.RELEASE)
    message = message.model_copy(update={"body": {"alert_id": 8}})
    assert ack_of(bike.handle_command(encode(sign(message, KEY)))).status == AckStatus.REJECTED
    assert bike.state.frozen


def test_unsigned_release_is_refused(bike):
    bike.raise_alert(theft_body())
    bike.state.open_alert_id = 7
    message = command(MessageType.RELEASE, key=None).model_copy(update={"body": {"alert_id": 7}})
    assert ack_of(bike.handle_command(encode(message))).status == AckStatus.BAD_SIG
    assert bike.state.frozen


def test_release_rearms_detection(bike):
    unit = TheftUnit(bike, Config(), HOME)
    bike.raise_alert(theft_body())
    bike.state.open_alert_id = 3
    unit.state = State(mode=Mode.SIREN, anchor=HOME)
    message = sign(command(MessageType.RELEASE).model_copy(update={"body": {"alert_id": 3}}), KEY)
    assert ack_of(bike.handle_command(encode(message))).status == AckStatus.OK
    assert unit.state.mode == Mode.PARKED_IDLE


async def test_siren_off_ack_is_recorded(client, bike):
    alert_id = await open_alert(bike)
    await client.post(f"/alerts/{alert_id}/silence", headers=await operator_headers(client))
    await deliver(bike)
    [queued] = await commands_for_alert()
    assert (queued.ack_status, queued.acked_at is not None) == ("ok", True)


# --- operator commands that expire before the bike is reachable ---------------------------------------


async def expire_all_commands() -> None:
    """The bike was offline for longer than every queued command's lifetime."""
    async with SessionLocal() as session:
        await session.execute(update(Command).values(issued_at=Command.issued_at - timedelta(minutes=5),
                                                     expires_at=Command.expires_at - timedelta(minutes=5)))
        await session.commit()


async def test_resolve_during_a_long_outage_still_unfreezes_the_bike(client, bike):
    alert_id = await open_alert(bike)
    await client.post(f"/alerts/{alert_id}/resolve", headers=await operator_headers(client))
    await expire_all_commands()

    # The bike comes back and is handed the old RELEASE: it answers "expired" and stays frozen.
    [[ack, *_]] = await deliver(bike)
    assert AckBody.model_validate(ack.body).status == AckStatus.EXPIRED
    assert bike.state.frozen and (await bike_row()).status == "frozen"

    await resend_operator_commands(datetime.now(UTC))
    assert [c.type for c in await commands_for_alert()] == ["RELEASE", "RELEASE"]
    await deliver(bike)
    assert not bike.state.frozen and (await bike_row()).status == "available"

    # Delivered now, so nothing more is sent.
    await resend_operator_commands(datetime.now(UTC))
    assert len(await commands_for_alert()) == 2


async def test_release_during_a_long_outage_resends_release_then_unlock(client, bike):
    alert_id = await open_alert(bike)
    headers = await operator_headers(client)
    await client.post(f"/alerts/{alert_id}/release", json={"reason": "recovery team"}, headers=headers)
    await expire_all_commands()

    await resend_operator_commands(datetime.now(UTC))
    assert [c.type for c in await commands_for_alert()] == ["RELEASE", "UNLOCK", "RELEASE", "UNLOCK"]
    await deliver(bike)
    assert bike.state.lock_state == LockState.UNLOCKED and not bike.state.frozen


async def test_silence_during_a_long_outage_is_resent_while_the_siren_sounds(client, bike):
    alert_id = await open_alert(bike)
    async with SessionLocal() as session:
        await session.execute(update(Alert).values(siren_on=True))
        await session.commit()
    await client.post(f"/alerts/{alert_id}/silence", headers=await operator_headers(client))
    await expire_all_commands()

    await resend_operator_commands(datetime.now(UTC))
    assert [c.type for c in await commands_for_alert()] == ["SIREN_OFF", "SIREN_OFF"]


async def test_nothing_is_resent_for_an_alert_still_open(client, bike):
    await open_alert(bike)
    await expire_all_commands()
    await resend_operator_commands(datetime.now(UTC))
    assert await commands_for_alert() == []
