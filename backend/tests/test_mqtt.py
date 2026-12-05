import asyncio
import itertools
import uuid
from datetime import UTC, datetime, timedelta

import aiomqtt
import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.commands import to_ms
from app.config import settings
from app.db import SessionLocal
from app.models import Bike, Command, Ride, User
from app.mqtt import Inbox, dispatch_pending, run_bridge
from app.reconcile import sweep
from protocol.envelope import Envelope, MessageType, decode, derive_bike_key, encode, sign, verify
from tests.conftest import auth_headers
from tests.test_unlock import BROKE, RICH, unlock

seqs = itertools.count(1)


def key(bike: str) -> str:
    return derive_bike_key(settings.command_master_key, bike)


def from_bike(
    type: MessageType, body: dict, bike: str = "B001", seq: int | None = None, signed_with: str | None = None
) -> bytes:
    message = Envelope(
        msg_id=uuid.uuid4(),
        bike_id=bike,
        dir="up",
        type=type,
        issued_at=to_ms(datetime.now(UTC)),
        seq=next(seqs) if seq is None else seq,
        body=body,
    )
    return encode(sign(message, signed_with or key(bike)))


def ack_body(command: Command, status: str = "ok", state: str = "unlocked") -> dict:
    return {"cmd_msg_id": str(command.cmd_id), "status": status, "lock_ts": 1_764_600_000_000, "state": state}


def state_body(lock_state: str, last: Command | None = None, session: str = "s1") -> dict:
    return {"lock_state": lock_state, "last_cmd_msg_id": str(last.cmd_id) if last else None, "session_id": session}


async def send_ack(inbox: Inbox, command: Command, status: str = "ok", state: str = "unlocked") -> None:
    await inbox.handle("bikes/B001/ack", from_bike(MessageType.ACK, ack_body(command, status, state)))


async def send_state(inbox: Inbox, type: MessageType, body: dict, seq: int | None = None) -> None:
    await inbox.handle("bikes/B001/status", from_bike(type, body, seq=seq))


async def commands(type: str) -> list[Command]:
    async with SessionLocal() as s:
        return list(await s.scalars(select(Command).where(Command.type == type).order_by(Command.issued_at)))


async def bike_and_ride(ride_id: int) -> tuple[Bike, Ride]:
    async with SessionLocal() as s:
        ride = await s.get_one(Ride, ride_id)
        return await s.get_one(Bike, ride.bike_id), ride


@pytest.fixture
async def pending(client: AsyncClient) -> tuple[int, Command]:
    """A ride waiting for bike B001 to acknowledge its unlock."""
    ride = (await unlock(client, await auth_headers(client, RICH))).json()
    [command] = await commands("UNLOCK")
    return ride["id"], command


def after_deadline() -> datetime:
    return datetime.now(UTC) + timedelta(seconds=settings.command_ttl_seconds + settings.ack_grace_seconds + 1)


class Published(list):
    async def __call__(self, topic: str, payload: bytes, qos: int) -> None:
        self.append((topic, decode(payload), qos))


async def test_dispatch_publishes_a_signed_command_once(pending):
    ride_id, command = pending
    published = Published()

    await dispatch_pending(published)
    await dispatch_pending(published)

    [(topic, message, qos)] = published
    assert (topic, qos) == ("bikes/B001/cmd", 1)
    assert (message.msg_id, message.type, message.body) == (command.cmd_id, "UNLOCK", {"ride_id": ride_id})
    assert message.expires_at == to_ms(command.expires_at)
    assert verify(message, key("B001"))
    [sent] = await commands("UNLOCK")
    assert sent.delivered_at is not None


async def test_failed_publish_is_retried(pending):
    async def broker_down(topic: str, payload: bytes, qos: int) -> None:
        raise aiomqtt.MqttError("broker down")

    with pytest.raises(aiomqtt.MqttError):
        await dispatch_pending(broker_down)
    published = Published()
    await dispatch_pending(published)

    assert len(published) == 1


@pytest.mark.parametrize("changes", [{"expires_at": datetime(2000, 1, 1, tzinfo=UTC)}, {"mode": "poll"}])
async def test_expired_and_polling_commands_are_not_published(pending, changes):
    async with SessionLocal() as s:
        command = await s.get_one(Command, pending[1].cmd_id)
        for name, value in changes.items():
            setattr(command, name, value)
        await s.commit()
    published = Published()

    await dispatch_pending(published)

    assert published == []


async def test_signing_can_be_switched_off(pending, monkeypatch):
    monkeypatch.setattr(settings, "command_signing", False)
    published = Published()

    await dispatch_pending(published)
    unsigned = decode(from_bike(MessageType.ACK, ack_body(pending[1]))).model_copy(update={"sig": None})
    await Inbox().handle("bikes/B001/ack", encode(unsigned))

    assert published[0][1].sig is None
    assert (await bike_and_ride(pending[0]))[1].status == "active"


@pytest.mark.parametrize("status", ["ok", "duplicate"])
async def test_ack_with_open_lock_starts_the_ride(pending, status):
    ride_id, command = pending

    await send_ack(Inbox(), command, status)

    bike, ride = await bike_and_ride(ride_id)
    assert (ride.status, bike.status, bike.lock_state) == ("active", "in_ride", "unlocked")
    assert to_ms(ride.started_at) == 1_764_600_000_000
    [acked] = await commands("UNLOCK")
    assert (acked.ack_status, acked.acked_at is not None) == (status, True)


@pytest.mark.parametrize("status", ["expired", "duplicate", "bad_sig", "rejected_frozen", "rejected"])
async def test_ack_with_closed_lock_fails_the_ride(pending, status):
    ride_id, command = pending

    await send_ack(Inbox(), command, status, "locked")

    bike, ride = await bike_and_ride(ride_id)
    assert (ride.status, bike.status) == ("failed", "available")


async def test_missing_ack_fails_the_ride_only_after_the_grace_period(client, pending):
    ride_id, command = pending

    await sweep(command.expires_at + timedelta(seconds=settings.ack_grace_seconds - 1))
    assert (await bike_and_ride(ride_id))[1].status == "pending_unlock"
    await sweep(after_deadline())

    bike, ride = await bike_and_ride(ride_id)
    assert (ride.status, bike.status) == ("failed", "available")
    headers = await auth_headers(client, RICH)
    assert (await client.get("/rides/current", headers=headers)).json() is None
    assert (await unlock(client, headers)).status_code == 201


async def test_late_ack_relocks_the_bike_until_it_confirms(pending):
    ride_id, command = pending
    inbox = Inbox()
    await sweep(after_deadline())

    await send_ack(inbox, command)
    await send_ack(inbox, command)

    bike, ride = await bike_and_ride(ride_id)
    assert (ride.status, bike.status, bike.lock_state) == ("failed", "maintenance", "unlocked")
    [relock] = await commands("LOCK")
    assert relock.ride_id == ride_id
    published = Published()
    await dispatch_pending(published)
    assert [(topic, message.type) for topic, message, _ in published] == [("bikes/B001/cmd", "LOCK")]

    await send_ack(inbox, relock, "ok", "locked")

    bike, _ = await bike_and_ride(ride_id)
    assert (bike.status, bike.lock_state) == ("available", "locked")


async def test_unconfirmed_relock_is_resent_after_it_expires(pending):
    ride_id, command = pending
    inbox = Inbox()
    await sweep(after_deadline())
    await send_ack(inbox, command)

    await sweep(datetime.now(UTC))
    assert len(await commands("LOCK")) == 1
    await sweep(after_deadline())

    first, second = await commands("LOCK")
    assert first.cmd_id != second.cmd_id
    await send_state(inbox, MessageType.STATE, state_body("locked", second))
    assert (await bike_and_ride(ride_id))[0].status == "available"


async def test_late_ack_leaves_a_bike_another_rider_has_claimed(client, pending):
    _, command = pending
    await sweep(after_deadline())
    async with SessionLocal() as s:
        (await s.scalar(select(User).where(User.email == BROKE))).wallet_cents = 100_000
        await s.commit()
    second = (await unlock(client, await auth_headers(client, BROKE))).json()

    await send_ack(Inbox(), command)

    bike, ride = await bike_and_ride(second["id"])
    assert (bike.status, ride.status) == ("in_ride", "pending_unlock")
    assert await commands("LOCK") == []


async def test_sweeper_leaves_a_locked_bike_in_maintenance(pending):
    ride_id, _ = pending
    await sweep(after_deadline())
    async with SessionLocal() as s:
        (await s.scalar(select(Bike).where(Bike.lock_id == "B001"))).status = "maintenance"
        await s.commit()

    await send_state(Inbox(), MessageType.HEARTBEAT, state_body("locked"))
    await sweep(after_deadline())

    assert (await bike_and_ride(ride_id))[0].status == "maintenance"
    assert await commands("LOCK") == []


async def test_state_report_starts_a_ride_whose_ack_was_lost(pending):
    ride_id, command = pending

    await send_state(Inbox(), MessageType.STATE, state_body("unlocked", command))

    assert (await bike_and_ride(ride_id))[1].status == "active"
    [unacked] = await commands("UNLOCK")
    assert unacked.acked_at is None


async def test_state_report_of_an_open_bike_after_failure_relocks_it(pending):
    ride_id, command = pending
    await sweep(after_deadline())

    await send_state(Inbox(), MessageType.STATE, state_body("unlocked", command))

    assert (await bike_and_ride(ride_id))[0].status == "maintenance"
    assert len(await commands("LOCK")) == 1


async def test_older_status_is_ignored(pending):
    ride_id, command = pending
    inbox = Inbox()
    await send_state(inbox, MessageType.HEARTBEAT, state_body("locked"), seq=10)

    await send_state(inbox, MessageType.STATE, state_body("unlocked", command), seq=9)

    bike, ride = await bike_and_ride(ride_id)
    assert (bike.lock_state, ride.status) == ("locked", "pending_unlock")


async def test_last_will_applies_only_to_the_current_session(pending):
    ride_id, _ = pending
    inbox = Inbox()
    await send_state(inbox, MessageType.STATE, state_body("locked", session="new"), seq=10)

    await send_state(inbox, MessageType.OFFLINE, {"session_id": "old"}, seq=1)
    assert (await bike_and_ride(ride_id))[0].lock_state == "locked"
    await send_state(inbox, MessageType.OFFLINE, {"session_id": "new"}, seq=1)

    assert (await bike_and_ride(ride_id))[0].lock_state == "offline"


async def test_untrusted_messages_are_ignored(pending):
    ride_id, command = pending
    body = ack_body(command)
    unsigned = decode(from_bike(MessageType.ACK, body)).model_copy(update={"sig": None})
    attempts = [
        ("bikes/B001/ack", from_bike(MessageType.ACK, body, signed_with=key("B002"))),
        ("bikes/B001/ack", encode(unsigned)),
        ("bikes/B001/ack", from_bike(MessageType.ACK, body, bike="B002")),
        ("bikes/B002/ack", from_bike(MessageType.ACK, body, bike="B002")),
        ("bikes/B001/status", from_bike(MessageType.ACK, body)),
        ("bikes/B001/ack", from_bike(MessageType.ACK, {"status": "ok"})),
        ("bikes/B001/ack", b"not json"),
    ]
    inbox = Inbox()

    for topic, payload in attempts:
        await inbox.handle(topic, payload)

    assert (await bike_and_ride(ride_id))[1].status == "pending_unlock"


async def test_unlock_round_trip_through_the_broker(client):
    """Needs the Mosquitto container; the test plays the bike."""
    headers = await auth_headers(client, RICH)
    bridge = asyncio.create_task(run_bridge(Inbox()))
    try:
        async with asyncio.timeout(10), aiomqtt.Client(settings.mqtt_host, settings.mqtt_port) as bike:
            await bike.subscribe("bikes/B001/cmd", qos=1)
            ride = (await unlock(client, headers)).json()
            async for received in bike.messages:
                command = decode(received.payload)
                if command.body == {"ride_id": ride["id"]}:
                    break
            assert verify(command, key("B001"))
            [row] = await commands("UNLOCK")
            await bike.publish("bikes/B001/ack", from_bike(MessageType.ACK, ack_body(row)), qos=1)
            while (await client.get("/rides/current", headers=headers)).json()["status"] != "active":
                await asyncio.sleep(0.05)
    finally:
        bridge.cancel()
        await asyncio.gather(bridge, return_exceptions=True)
