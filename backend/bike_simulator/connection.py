"""The bike's MQTT connection."""

import asyncio
import logging
import socket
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


async def publish(client: aiomqtt.Client, message: Envelope) -> None:
    if message.type == MessageType.ACK:
        await client.publish(f"bikes/{message.bike_id}/ack", encode(message), qos=1)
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
        async for message in client.messages:
            if isinstance(message.payload, bytes):
                for reply in bike.handle_command(message.payload):
                    await publish(client, reply)


async def run(bike: Bike, broker: Broker) -> None:
    """Stay connected until cancelled. A reply lost to a dropped connection is covered by the next STATE."""
    while True:
        try:
            await serve(bike, broker)
        except aiomqtt.MqttError as error:
            logger.warning("connection lost, retrying: %s", error)
        await asyncio.sleep(RETRY_SECONDS)
