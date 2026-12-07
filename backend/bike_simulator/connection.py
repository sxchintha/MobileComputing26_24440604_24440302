"""The bike's MQTT connection."""

import asyncio
import logging
import socket

import aiomqtt

from bike_simulator.bike import Bike
from protocol.envelope import Envelope, MessageType, encode

logger = logging.getLogger(__name__)

RETRY_SECONDS = 1
# With Nagle's algorithm on, the reply to a QoS 1 command waits until the broker's TCP ACK for the
# PUBACK arrives. The HTTP modes already have it off, as asyncio does that by default.
SOCKET_OPTIONS = ((socket.IPPROTO_TCP, socket.TCP_NODELAY, 1),)


async def publish(client: aiomqtt.Client, message: Envelope) -> None:
    if message.type == MessageType.ACK:
        await client.publish(f"bikes/{message.bike_id}/ack", encode(message), qos=1)
    else:
        # Retained, so a backend that connects later still learns the latest state.
        await client.publish(f"bikes/{message.bike_id}/status", encode(message), qos=1, retain=True)


async def serve(bike: Bike, host: str, port: int) -> None:
    """Handle commands over one connection, until it fails."""
    will = aiomqtt.Will(f"bikes/{bike.id}/status", encode(bike.new_session()), qos=1, retain=True)
    # A persistent session makes the broker keep commands sent while the bike is disconnected.
    async with aiomqtt.Client(
        host, port, identifier=bike.id, clean_session=False, will=will, socket_options=SOCKET_OPTIONS
    ) as client:
        await client.subscribe(f"bikes/{bike.id}/cmd", qos=1)
        await publish(client, bike.state_message())
        logger.info("%s connected, lock %s", bike.id, bike.state.lock_state)
        async for message in client.messages:
            if isinstance(message.payload, bytes):
                for reply in bike.handle_command(message.payload):
                    await publish(client, reply)


async def run(bike: Bike, host: str, port: int) -> None:
    """Stay connected until cancelled. A reply lost to a dropped connection is covered by the next STATE."""
    while True:
        try:
            await serve(bike, host, port)
        except aiomqtt.MqttError as error:
            logger.warning("connection lost, retrying: %s", error)
        await asyncio.sleep(RETRY_SECONDS)
