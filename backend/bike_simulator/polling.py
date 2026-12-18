"""The bike's HTTP connection, for polling and long-polling mode."""

import asyncio
import json
import logging
import ssl
from contextlib import suppress

import httpx

from bike_simulator.bike import Bike
from protocol.envelope import Envelope, MessageType, derive_bike_token, encode

logger = logging.getLogger(__name__)

RETRY_SECONDS = 1
REQUEST_TIMEOUT_SECONDS = 10
LONG_POLL_SECONDS = 25


def client_for(api_url: str, bike_key: str, ca_certs: str | None = None) -> httpx.AsyncClient:
    """`ca_certs` is the CA that signed the backend's certificate, for an https URL."""
    return httpx.AsyncClient(
        base_url=api_url,
        verify=ssl.create_default_context(cafile=ca_certs) if ca_certs else True,
        headers={"Authorization": f"Bearer {derive_bike_token(bike_key)}"},
        timeout=REQUEST_TIMEOUT_SECONDS,
        # One connection is reused, as MQTT keeps one open. httpx would otherwise close it after 5 s idle.
        limits=httpx.Limits(keepalive_expiry=None),
    )


ALERT_TYPES = {MessageType.ALERT, MessageType.ALERT_UPDATE}
RESEND_SECONDS = 5
HEARTBEAT_SECONDS = 30


async def post(client: httpx.AsyncClient, message: Envelope) -> list[bytes]:
    """Send one message. Alerts are answered in the response with ALERT_ACK envelopes."""
    if message.type in ALERT_TYPES:
        path = "alerts"
    elif message.type == MessageType.MOTION_TELEMETRY:
        path = "telemetry"
    else:
        path = "acks" if message.type == MessageType.ACK else "status"
    response = await client.post(f"/bikes/{message.bike_id}/{path}", content=encode(message))
    response.raise_for_status()
    if path != "alerts":
        return []
    return [json.dumps(reply).encode() for reply in response.json()["replies"]]


async def send_theft_messages(bike: Bike, client: httpx.AsyncClient) -> None:
    """Alerts until acknowledged, tracking positions as they come, and heartbeats, between polls."""
    loop = asyncio.get_running_loop()
    next_resend = next_heartbeat = loop.time()
    while True:
        changed = bike.outbox_changed
        changed.clear()
        now = loop.time()
        if now >= next_resend:
            for alert in bike.pending_alert_messages():
                bike.count_sent(alert, len(encode(alert)))
                for reply in await post(client, alert):
                    bike.handle_command(reply)
            next_resend = now + RESEND_SECONDS
        for update in bike.take_updates():
            await post(client, update)
            bike.count_sent(update, len(encode(update)))
        if now >= next_heartbeat:
            heartbeat = bike.heartbeat_message()
            await post(client, heartbeat)
            bike.count_sent(heartbeat, len(encode(heartbeat)))
            next_heartbeat = now + HEARTBEAT_SECONDS
        with suppress(TimeoutError):
            await asyncio.wait_for(changed.wait(), 1)
        if changed.is_set():
            next_resend = loop.time()


async def fetch(client: httpx.AsyncClient, bike_id: str, wait: float) -> list[bytes]:
    response = await client.get(
        f"/bikes/{bike_id}/commands",
        params={"wait": wait} if wait else None,
        timeout=wait + REQUEST_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    return [json.dumps(command).encode() for command in response.json()["commands"]]


async def serve(bike: Bike, client: httpx.AsyncClient, poll_seconds: float | None) -> None:
    """Ask for commands until a request fails. No poll interval means long-polling."""
    bike.new_session()  # HTTP has no Last Will, so the backend is not told when the bike goes away
    await post(client, bike.state_message())
    logger.info("%s connected, lock %s", bike.id, bike.state.lock_state)
    loop = asyncio.get_running_loop()
    sender = asyncio.create_task(send_theft_messages(bike, client)) if bike.theft_enabled else None
    try:
        while True:
            if sender is not None and sender.done():
                sender.result()  # a failed request ends this connection, as a failed poll does
            asked_at = loop.time()
            for payload in await fetch(client, bike.id, 0 if poll_seconds else LONG_POLL_SECONDS):
                for reply in bike.handle_command(payload):
                    await post(client, reply)
            if poll_seconds:
                await asyncio.sleep(max(0, asked_at + poll_seconds - loop.time()))
    finally:
        if sender is not None:
            sender.cancel()


async def run(bike: Bike, client: httpx.AsyncClient, poll_seconds: float | None) -> None:
    """Keep asking until cancelled. A reply lost to a failed request is covered by the next STATE."""
    while True:
        try:
            await serve(bike, client, poll_seconds)
        except httpx.HTTPError as error:
            logger.warning("request failed, retrying: %r", error)
        # A polling bike waits for its next turn, so an outage does not make it poll faster.
        await asyncio.sleep(poll_seconds or RETRY_SECONDS)
