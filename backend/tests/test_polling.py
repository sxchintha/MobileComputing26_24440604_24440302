import asyncio
import json
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import uvicorn
from httpx import ASGITransport, AsyncClient

from app.config import settings
from app.db import SessionLocal
from app.main import app
from app.models import Bike as BikeRow
from app.models import Command
from app.mqtt import Inbox, dispatch_pending
from app.set_mode import set_mode
from bike_simulator import polling
from bike_simulator.__main__ import BikeSettings, connect
from bike_simulator.bike import Bike
from protocol.envelope import Envelope, MessageType, decode, derive_bike_key, derive_bike_token, verify
from tests.conftest import auth_headers
from tests.test_mqtt import Published, ack_body, bike_and_ride, commands, from_bike, state_body
from tests.test_unlock import RICH, unlock

KEY = derive_bike_key(settings.command_master_key, "B001")
AUTH = {"Authorization": f"Bearer {derive_bike_token(KEY)}"}


@pytest.fixture(autouse=True)
def fresh_inbox():
    # The app's inbox remembers each bike's latest status, which must not carry over between tests.
    app.state.inbox = Inbox()


@pytest.fixture
async def polled(client: AsyncClient) -> tuple[int, Command]:
    """A ride waiting for polling bike B001 to fetch and acknowledge its unlock."""
    await set_mode("B001", "poll")
    ride = (await unlock(client, await auth_headers(client, RICH))).json()
    [command] = await commands("UNLOCK")
    return ride["id"], command


async def fetch(client: AsyncClient, **params: float) -> list[Envelope]:
    response = await client.get("/bikes/B001/commands", headers=AUTH, params=params)
    assert response.status_code == 200, response.text
    return [decode(json.dumps(c).encode()) for c in response.json()["commands"]]


async def test_set_mode_changes_where_commands_go(client):
    await set_mode("B001", "longpoll")

    await unlock(client, await auth_headers(client, RICH))

    [command] = await commands("UNLOCK")
    assert command.mode == "longpoll"


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": f"Bearer {KEY}"}, {"Authorization": f"Bearer {derive_bike_token('another-key')}"}],
)
async def test_a_bike_needs_its_own_token(client, headers):
    response = await client.get("/bikes/B001/commands", headers=headers)

    assert response.status_code == 401


async def test_one_bike_cannot_read_anothers_commands(client, polled):
    response = await client.get("/bikes/B002/commands", headers=AUTH)

    assert response.status_code == 401


async def test_pending_commands_are_signed_and_repeated_until_answered(client, polled):
    ride_id, command = polled

    [first] = await fetch(client)
    [delivered] = await commands("UNLOCK")
    [again] = await fetch(client)

    assert (first.msg_id, first.type, first.body) == (command.cmd_id, "UNLOCK", {"ride_id": ride_id})
    assert verify(first, KEY)
    assert again == first
    assert delivered.delivered_at is not None
    assert (await commands("UNLOCK"))[0].delivered_at == delivered.delivered_at

    ack = from_bike(MessageType.ACK, ack_body(command))
    assert (await client.post("/bikes/B001/acks", headers=AUTH, content=ack)).status_code == 204

    assert await fetch(client) == []
    bike, ride = await bike_and_ride(ride_id)
    assert (ride.status, bike.lock_state) == ("active", "unlocked")


async def test_polling_commands_are_not_published_over_mqtt(polled):
    published = Published()

    await dispatch_pending(published)

    assert published == []


@pytest.mark.parametrize("changes", [{"expires_at": datetime(2000, 1, 1, tzinfo=UTC)}, {"mode": "mqtt"}])
async def test_expired_and_mqtt_commands_are_not_handed_out(client, polled, changes):
    async with SessionLocal() as s:
        command = await s.get_one(Command, polled[1].cmd_id)
        for name, value in changes.items():
            setattr(command, name, value)
        await s.commit()

    assert await fetch(client) == []


async def test_long_poll_returns_as_soon_as_a_command_is_added(client):
    await set_mode("B001", "longpoll")
    headers = await auth_headers(client, RICH)
    waiting = asyncio.create_task(fetch(client, wait=10))
    await asyncio.sleep(0.2)
    assert not waiting.done()

    await unlock(client, headers)

    # Well under the one-second recheck, so it was the new-command signal that woke it.
    [command] = await asyncio.wait_for(waiting, 0.5)
    assert command.type == MessageType.UNLOCK


async def test_long_poll_returns_empty_when_the_wait_ends(client):
    started = asyncio.get_running_loop().time()

    assert await fetch(client, wait=0.3) == []

    assert asyncio.get_running_loop().time() - started >= 0.3


async def test_status_report_updates_the_bike(client):
    report = from_bike(MessageType.STATE, state_body("unlocked"))

    assert (await client.post("/bikes/B001/status", headers=AUTH, content=report)).status_code == 204

    async with SessionLocal() as s:
        assert (await s.get_one(BikeRow, 1)).lock_state == "unlocked"


@pytest.mark.parametrize(
    ("path", "content"),
    [
        ("acks", b"not json"),
        ("acks", from_bike(MessageType.STATE, state_body("unlocked"))),
        ("status", from_bike(MessageType.STATE, state_body("unlocked"), signed_with="another-key")),
        ("status", from_bike(MessageType.STATE, state_body("unlocked", session="s1"), bike="B002")),
        ("status", from_bike(MessageType.STATE, {"lock_state": "ajar", "session_id": "s1"})),
    ],
)
async def test_untrusted_messages_are_refused(client, path, content):
    response = await client.post(f"/bikes/B001/{path}", headers=AUTH, content=content)

    assert response.status_code == 400
    async with SessionLocal() as s:
        assert (await s.get_one(BikeRow, 1)).lock_state == "locked"


class FlakyTransport(ASGITransport):
    """The app, except that requests fail while `failing` returns True."""

    def __init__(self) -> None:
        super().__init__(app=app)
        self.failing: Callable[[httpx.Request], bool] = lambda request: False
        self.paths: list[str] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.paths.append(request.url.path)
        if self.failing(request):
            raise httpx.ConnectError("no network", request=request)
        return await super().handle_async_request(request)


@pytest.fixture
def network() -> FlakyTransport:
    return FlakyTransport()


@pytest.fixture(params=["poll", "longpoll"])
async def running_bike(
    request, network: FlakyTransport, tmp_path: Path, monkeypatch
) -> AsyncIterator[Bike]:
    monkeypatch.setattr(polling, "RETRY_SECONDS", 0.05)
    monkeypatch.setattr(polling, "LONG_POLL_SECONDS", 0.2)
    await set_mode("B001", request.param)
    bike = Bike("B001", KEY, tmp_path / "B001.json")
    async with AsyncClient(transport=network, base_url="http://test", headers=AUTH) as http:
        task = asyncio.create_task(polling.run(bike, http, 0.05 if request.param == "poll" else None))
        yield bike
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def wait_for_ride(ride_id: int, status: str) -> None:
    async with asyncio.timeout(5):
        while (await bike_and_ride(ride_id))[1].status != status:
            await asyncio.sleep(0.02)


async def test_a_polling_bike_opens_and_the_ride_starts(client, running_bike):
    ride = (await unlock(client, await auth_headers(client, RICH))).json()

    await wait_for_ride(ride["id"], "active")

    assert running_bike.state.lock_state == "unlocked"
    [command] = await commands("UNLOCK")
    assert command.ack_status == "ok"


async def test_a_lost_ack_is_covered_after_reconnecting(client, running_bike, network):
    lost = []

    def lose_first_ack(request: httpx.Request) -> bool:
        if request.url.path.endswith("/acks") and not lost:
            lost.append(request)
            return True
        return False

    network.failing = lose_first_ack
    ride = (await unlock(client, await auth_headers(client, RICH))).json()

    await wait_for_ride(ride["id"], "active")

    assert lost
    # The bike reported its state again, from a new session.
    assert network.paths.count("/bikes/B001/status") >= 2


async def test_a_bike_keeps_trying_through_an_outage(client, running_bike, network):
    network.failing = lambda request: request.url.path.startswith("/bikes/")
    headers = await auth_headers(client, RICH)
    ride = (await unlock(client, headers)).json()
    await asyncio.sleep(0.5)
    assert running_bike.state.lock_state == "locked"

    network.failing = lambda request: False

    await wait_for_ride(ride["id"], "active")


@pytest.fixture
async def server() -> AsyncIterator[str]:
    """The app on a real port, so the bike's own HTTP client and settings are used."""
    config = uvicorn.Config(app, port=0, lifespan="off", log_level="warning", timeout_graceful_shutdown=1)
    instance = uvicorn.Server(config)
    task = asyncio.create_task(instance.serve())
    async with asyncio.timeout(5):
        while not instance.started:
            await asyncio.sleep(0.01)
    yield f"http://127.0.0.1:{instance.servers[0].sockets[0].getsockname()[1]}"
    instance.should_exit = True
    await task


@pytest.mark.parametrize("mode", ["poll", "longpoll"])
async def test_a_bike_opens_over_real_http(client, server, tmp_path, mode):
    await set_mode("B001", mode)
    settings_ = BikeSettings(id="B001", key=KEY, mode=mode, poll_seconds=0.1, api_url=server)
    task = asyncio.create_task(connect(Bike("B001", KEY, tmp_path / "B001.json"), settings_))
    try:
        ride = (await unlock(client, await auth_headers(client, RICH))).json()
        await wait_for_ride(ride["id"], "active")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
