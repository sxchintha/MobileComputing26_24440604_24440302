import asyncio
import socket
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import aiomqtt
import pytest

from app.config import settings
from app.mqtt import Inbox, run_bridge
from bike_simulator.bike import Bike, now_ms
from bike_simulator.connection import Broker, run
from protocol.bodies import AckBody, AckStatus, LockState, StateBody
from protocol.envelope import Envelope, MessageType, decode, derive_bike_key, encode, sign, verify
from tests.conftest import auth_headers
from tests.test_unlock import RICH, unlock

KEY = derive_bike_key(settings.command_master_key, "B001")


def command(
    type: MessageType = MessageType.UNLOCK, bike: str = "B001", expires_in_ms: int = 30_000, key: str | None = KEY
) -> Envelope:
    now = now_ms()
    message = Envelope(
        msg_id=uuid.uuid4(),
        bike_id=bike,
        dir="down",
        type=type,
        issued_at=now,
        expires_at=now + expires_in_ms,
        body={"ride_id": 1},
    )
    return message if key is None else sign(message, key)


def handle(bike: Bike, message: Envelope) -> list[Envelope]:
    return bike.handle_command(encode(message))


def ack_of(replies: list[Envelope]) -> AckBody:
    assert replies[0].type == MessageType.ACK
    return AckBody.model_validate(replies[0].body)


@pytest.fixture
def state_file(tmp_path: Path) -> Path:
    return tmp_path / "B001.json"


@pytest.fixture
def bike(state_file: Path) -> Bike:
    return Bike("B001", KEY, state_file)


def test_unlock_opens_the_lock_then_reports_state(bike):
    unlock_command = command()

    replies = handle(bike, unlock_command)

    ack = ack_of(replies)
    assert (ack.cmd_msg_id, ack.status, ack.state) == (unlock_command.msg_id, AckStatus.OK, LockState.UNLOCKED)
    state = StateBody.model_validate(replies[1].body)
    assert (state.lock_state, state.last_cmd_msg_id) == (LockState.UNLOCKED, unlock_command.msg_id)
    assert all(verify(reply, KEY) for reply in replies)
    assert replies[1].seq > replies[0].seq


def test_lock_command_closes_the_lock(bike):
    handle(bike, command())

    ack = ack_of(handle(bike, command(MessageType.LOCK)))

    assert (ack.status, ack.state) == (AckStatus.OK, LockState.LOCKED)


def test_repeat_after_a_restart_is_a_duplicate_with_the_original_time(bike, state_file):
    unlock_command = command()
    first = handle(bike, unlock_command)

    restarted = Bike("B001", KEY, state_file)
    replies = handle(restarted, unlock_command)

    ack = ack_of(replies)
    assert (ack.status, ack.state, ack.lock_ts) == (AckStatus.DUPLICATE, LockState.UNLOCKED, ack_of(first).lock_ts)
    assert len(replies) == 1
    assert replies[0].seq > first[-1].seq


def test_expired_command_is_rejected(bike):
    replies = handle(bike, command(expires_in_ms=-1))

    assert (ack_of(replies).status, ack_of(replies).state) == (AckStatus.EXPIRED, LockState.LOCKED)
    assert len(replies) == 1


def test_forged_command_does_not_use_up_the_genuine_id(bike):
    genuine = command()
    forged = sign(genuine, derive_bike_key(settings.command_master_key, "B002"))

    assert ack_of(handle(bike, forged)).status == AckStatus.BAD_SIG
    assert ack_of(handle(bike, genuine.model_copy(update={"sig": None}))).status == AckStatus.BAD_SIG
    assert ack_of(handle(bike, genuine)).status == AckStatus.OK


def test_commands_not_built_yet_are_rejected(bike):
    # LOCK_WHEN_STOPPED is refused by a parked bike (it only applies during a ride).
    assert ack_of(handle(bike, command(MessageType.LOCK_WHEN_STOPPED))).status == AckStatus.REJECTED
    assert handle(bike, command(MessageType.ALERT_ACK)) == []


def test_messages_that_are_not_for_this_bike_are_ignored(bike):
    assert handle(bike, command(bike="B002")) == []
    assert bike.handle_command(b"not json") == []
    assert bike.state.lock_state == LockState.LOCKED


def test_signing_can_be_switched_off(state_file):
    unsigned = Bike("B001", None, state_file)

    replies = handle(unsigned, command(key=None))

    assert ack_of(replies).status == AckStatus.OK
    assert replies[0].sig is None


# The tests below need the Mosquitto container. B020 avoids a bike someone may be running by hand.
BIKE = "B020"
BIKE_KEY = derive_bike_key(settings.command_master_key, BIKE)
STATUS_TOPIC = f"bikes/{BIKE}/status"


async def forget_bike_on_broker() -> None:
    async with aiomqtt.Client(settings.mqtt_host, settings.mqtt_port, identifier=BIKE, clean_session=True) as client:
        await client.publish(STATUS_TOPIC, b"", qos=1, retain=True)


async def next_status(observer: aiomqtt.Client, type: MessageType) -> Envelope:
    async for received in observer.messages:
        if received.payload and (message := decode(received.payload)).type == type:
            assert verify(message, BIKE_KEY)
            return message
    raise AssertionError("observer disconnected")


async def stop(task: asyncio.Task[None]) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.fixture
async def observer() -> AsyncIterator[aiomqtt.Client]:
    await forget_bike_on_broker()
    async with aiomqtt.Client(settings.mqtt_host, settings.mqtt_port) as client:
        await client.subscribe(STATUS_TOPIC, qos=1)
        yield client
    await forget_bike_on_broker()


async def test_unlock_sent_while_the_bike_is_offline_arrives_on_reconnect(client, observer, tmp_path):
    simulated = Bike(BIKE, BIKE_KEY, tmp_path / "bike.json")
    headers = await auth_headers(client, RICH)
    tasks = [asyncio.create_task(run_bridge(Inbox()))]
    try:
        async with asyncio.timeout(15):
            first = asyncio.create_task(run(simulated, Broker(settings.mqtt_host, settings.mqtt_port)))
            tasks.append(first)
            await next_status(observer, MessageType.STATE)
            await stop(first)

            assert (await unlock(client, headers, f"BIKE-{BIKE}")).status_code == 201
            await asyncio.sleep(0.5)  # let the backend publish while the bike is away
            tasks.append(asyncio.create_task(run(simulated, Broker(settings.mqtt_host, settings.mqtt_port))))

            while (await client.get("/rides/current", headers=headers)).json()["status"] != "active":
                await asyncio.sleep(0.05)
        assert simulated.state.lock_state == LockState.UNLOCKED
    finally:
        for task in tasks:
            await stop(task)


async def test_replies_are_not_held_back_by_nagle(observer, tmp_path, monkeypatch):
    sockets = []

    class Recorded(aiomqtt.Client):
        async def __aenter__(self):
            await super().__aenter__()
            sockets.append(self._client.socket())
            return self

    monkeypatch.setattr(aiomqtt, "Client", Recorded)
    simulated = Bike(BIKE, BIKE_KEY, tmp_path / "bike.json")
    task = asyncio.create_task(run(simulated, Broker(settings.mqtt_host, settings.mqtt_port)))
    try:
        async with asyncio.timeout(15):
            await next_status(observer, MessageType.STATE)
        assert sockets[0].getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY)
    finally:
        await stop(task)


async def forward(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(4096):
            writer.write(data)
            await writer.drain()
    finally:
        writer.close()


async def test_dropped_connection_sends_the_last_will_then_a_new_state(observer, tmp_path):
    connections: list[asyncio.StreamWriter] = []

    async def relay(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        broker_reader, broker_writer = await asyncio.open_connection(settings.mqtt_host, settings.mqtt_port)
        connections.extend([writer, broker_writer])
        await asyncio.gather(forward(reader, broker_writer), forward(broker_reader, writer), return_exceptions=True)

    def cut() -> None:
        """Drop every connection without an MQTT disconnect, as a lost network would."""
        for connection in connections:
            connection.transport.abort()
        connections.clear()

    server = await asyncio.start_server(relay, "127.0.0.1", 0)
    simulated = Bike(BIKE, BIKE_KEY, tmp_path / "bike.json")
    task = asyncio.create_task(run(simulated, Broker("127.0.0.1", server.sockets[0].getsockname()[1])))
    try:
        async with asyncio.timeout(15):
            before = await next_status(observer, MessageType.STATE)
            cut()
            will = await next_status(observer, MessageType.OFFLINE)
            after = await next_status(observer, MessageType.STATE)
        assert will.body["session_id"] == before.body["session_id"] != after.body["session_id"]
        assert after.seq > before.seq
    finally:
        await stop(task)
        cut()
        server.close()


async def test_a_short_keepalive_notices_a_connection_that_goes_silent(observer, tmp_path):
    """The relay keeps the connection open but passes nothing, as an outage does before TCP gives up."""
    silent_links: list[asyncio.Event] = []
    bike_sides: list[asyncio.StreamWriter] = []

    async def pass_on(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, silent: asyncio.Event) -> None:
        try:
            while data := await reader.read(4096):
                if not silent.is_set():
                    writer.write(data)
                    await writer.drain()
        finally:
            # A silent link must not close the bike's side, or the bike would learn of it without the keepalive.
            if not silent.is_set():
                writer.close()

    async def relay(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        silent = asyncio.Event()
        silent_links.append(silent)
        bike_sides.append(writer)
        broker_reader, broker_writer = await asyncio.open_connection(settings.mqtt_host, settings.mqtt_port)
        await asyncio.gather(
            pass_on(reader, broker_writer, silent), pass_on(broker_reader, writer, silent), return_exceptions=True
        )

    server = await asyncio.start_server(relay, "127.0.0.1", 0)
    simulated = Bike(BIKE, BIKE_KEY, tmp_path / "bike.json")
    port = server.sockets[0].getsockname()[1]
    task = asyncio.create_task(run(simulated, Broker("127.0.0.1", port, keepalive=1)))
    try:
        # With the default of 60 s, the broker would take about 90 s to publish the Last Will.
        async with asyncio.timeout(20):
            before = await next_status(observer, MessageType.STATE)
            for silent in silent_links:
                silent.set()
            will = await next_status(observer, MessageType.OFFLINE)
            after = await next_status(observer, MessageType.STATE)
        assert will.body["session_id"] == before.body["session_id"] != after.body["session_id"]
    finally:
        await stop(task)
        for writer in bike_sides:
            writer.close()
        server.close()
