"""The bike's MQTT connection."""

import asyncio
import logging
import socket
from contextlib import suppress
from dataclasses import dataclass

import aiomqtt

from bike_simulator.bike import Bike
from protocol.envelope import Envelope, MessageType, encode

logger = logging.getLogger(__name__)

RETRY_SECONDS = 1
# With Nagle's algorithm on, the reply to a QoS 1 command waits until the broker's TCP ACK for the
# PUBACK arrives. The HTTP modes already have it off, as asyncio does that by default.
SOCKET_OPTIONS = ((socket.IPPROTO_TCP, socket.TCP_NODELAY, 1),)


@dataclass(frozen=True)
class Broker:
    host: str
    port: int
    # Set when the broker is not in its open mode.
    username: str | None = None
    password: str | None = None
    # CA certificate that signed the broker's certificate. Setting it turns TLS on.
    ca_certs: str | None = None
    # Seconds of silence before the bike checks the connection, and as many again before it gives up.
    keepalive: int = 60

    def client(self, identifier: str, will: aiomqtt.Will) -> aiomqtt.Client:
        # A persistent session makes the broker keep commands sent while the bike is disconnected.
        return aiomqtt.Client(
            self.host,
            self.port,
            identifier=identifier,
            clean_session=False,
            will=will,
            username=self.username,
            password=self.password,
            tls_params=aiomqtt.TLSParameters(ca_certs=self.ca_certs) if self.ca_certs else None,
            keepalive=self.keepalive,
            socket_options=SOCKET_OPTIONS,
        )


ALERT_TYPES = {MessageType.ALERT, MessageType.ALERT_UPDATE}
TELEMETRY_TYPES = {MessageType.MOTION_TELEMETRY, MessageType.RIDE_TELEMETRY}
RESEND_SECONDS = 5  # unacknowledged alerts are sent again this often
HEARTBEAT_SECONDS = 30
# A theft message whose broker confirmation (PUBACK) has not arrived by then is treated as a stuck connection.
CONFIRM_SECONDS = 10


async def publish(client: aiomqtt.Client, message: Envelope) -> None:
    if message.type == MessageType.ACK:
        await client.publish(f"bikes/{message.bike_id}/ack", encode(message), qos=1)
    elif message.type in ALERT_TYPES:
        await client.publish(f"bikes/{message.bike_id}/alert", encode(message), qos=1)
    elif message.type in TELEMETRY_TYPES:
        await client.publish(f"bikes/{message.bike_id}/telemetry", encode(message), qos=0)
    else:
        # Retained, so a backend that connects later still learns the latest state.
        await client.publish(f"bikes/{message.bike_id}/status", encode(message), qos=1, retain=True)


async def serve(bike: Bike, broker: Broker) -> None:
    """Handle commands over one connection, until it fails."""
    will = aiomqtt.Will(f"bikes/{bike.id}/status", encode(bike.new_session()), qos=1, retain=True)
    async with broker.client(bike.id, will) as client:
        await client.subscribe(f"bikes/{bike.id}/cmd", qos=1)
        await publish(client, bike.state_message())
        logger.info("%s connected, lock %s", bike.id, bike.state.lock_state)
        sender = asyncio.create_task(send_theft_messages(bike, client)) if bike.theft_enabled else None
        try:
            async for message in client.messages:
                if isinstance(message.payload, bytes):
                    for reply in bike.handle_command(message.payload):
                        await publish(client, reply)
        finally:
            if sender is not None:
                sender.cancel()


async def send_theft_messages(bike: Bike, client: aiomqtt.Client) -> None:
    """While connected: alerts until acknowledged, tracking positions as they come, and heartbeats."""
    loop = asyncio.get_running_loop()
    next_resend = next_heartbeat = loop.time()
    while True:
        changed = bike.outbox_changed
        changed.clear()
        now = loop.time()
        if now >= next_resend:
            for alert in bike.pending_alert_messages():
                await send_confirmed(bike, client, alert)
            next_resend = now + RESEND_SECONDS
        for update in bike.take_updates():
            await send_confirmed(bike, client, update)
        if now >= next_heartbeat:
            await send_confirmed(bike, client, bike.heartbeat_message())
            next_heartbeat = now + HEARTBEAT_SECONDS
        with suppress(TimeoutError):
            await asyncio.wait_for(changed.wait(), 1)
        if changed.is_set():
            next_resend = loop.time()  # a new alert goes out at once


async def send_confirmed(bike: Bike, client: aiomqtt.Client, message: Envelope) -> None:
    """Publish a theft message, waiting at most CONFIRM_SECONDS for the broker to confirm it.

    After an outage the confirmation of a QoS 1 message can be lost while the connection still looks open,
    and the publish would then wait forever, stopping every later alert, heartbeat and resend. Instead the
    connection is closed, the bike reconnects, and the alert (kept on disk until ALERT_ACK) is sent again."""
    try:
        await asyncio.wait_for(publish(client, message), CONFIRM_SECONDS)
    except TimeoutError:
        logger.warning("%s not confirmed within %d s; reconnecting", message.type, CONFIRM_SECONDS)
        sock = client._client.socket()  # aiomqtt's paho client: closing the socket makes the receive loop fail
        if sock is not None:
            with suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
        raise
    bike.count_sent(message, len(encode(message)))


async def run(bike: Bike, broker: Broker) -> None:
    """Stay connected until cancelled. A reply lost to a dropped connection is covered by the next STATE."""
    while True:
        try:
            await serve(bike, broker)
        except aiomqtt.MqttError as error:
            logger.warning("connection lost, retrying: %s", error)
        await asyncio.sleep(RETRY_SECONDS)
