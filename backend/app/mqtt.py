"""The backend's MQTT connection: sends queued commands and receives bike replies."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import UTC, datetime

import aiomqtt
from pydantic import ValidationError
from sqlalchemy import select

from app.alerts import alert_ack, apply_health, record_alert, record_update
from app.cloud_detection import CloudDetector
from app.commands import COMMAND_TYPES, build_envelope, from_ms, new_command
from app.config import settings
from app.db import SessionLocal
from app.models import Bike, Command
from app.reconcile import apply_ack, apply_offline, apply_state
from protocol.bodies import AckBody, AlertBody, AlertUpdateBody, HealthBody, MotionTelemetryBody, OfflineBody, StateBody
from protocol.envelope import (
    Envelope,
    MessageType,
    decode,
    derive_backend_mqtt_password,
    derive_bike_key,
    encode,
    verify,
)

logger = logging.getLogger(__name__)

RETRY_SECONDS = 1
# The name the broker's ACL file gives the backend.
BROKER_USER = "bikeshare-backend"
TOPIC_TYPES = {
    "ack": {MessageType.ACK},
    "status": {MessageType.STATE, MessageType.HEARTBEAT, MessageType.OFFLINE},
    "alert": {MessageType.ALERT, MessageType.ALERT_UPDATE},
    "telemetry": {MessageType.MOTION_TELEMETRY},
}

Publish = Callable[[str, bytes, int], Awaitable[None]]
# Sends a reply to the bike: over MQTT on its command topic, over HTTP in the response.
Reply = Callable[[Envelope], Awaitable[None]]


def read_message(topic: str, payload: bytes) -> Envelope | None:
    """Parse a message from a bike, or return None if it must not be trusted."""
    _, bike_code, kind = topic.split("/")
    try:
        message = decode(payload)
    except ValidationError:
        logger.warning("malformed message on %s", topic)
        return None
    if message.bike_id != bike_code or message.type not in TOPIC_TYPES[kind]:
        logger.warning("message of type %s for %s does not belong on %s", message.type, message.bike_id, topic)
        return None
    if settings.command_signing and not verify(message, derive_bike_key(settings.command_master_key, bike_code)):
        logger.warning("bad signature on %s", topic)
        return None
    return message


class Inbox:
    """Applies bike messages, remembering each bike's latest status so older ones are ignored."""

    def __init__(self) -> None:
        self._latest_status: dict[str, tuple[str, int]] = {}  # bike -> (session_id, seq)
        self.cloud = CloudDetector()  # cloud-mode theft detection, fed by MOTION_TELEMETRY

    async def handle(self, topic: str, payload: bytes, reply: Reply | None = None) -> bool:
        """Apply a message from a bike. False means it was refused. `reply` sends ALERT_ACKs."""
        message = read_message(topic, payload)
        if message is None or message.seq is None:
            return False
        try:
            if message.type in TOPIC_TYPES["alert"]:
                await self._apply_alert(message, message.seq, reply)
            elif message.type == MessageType.MOTION_TELEMETRY:
                await self._apply_telemetry(message)
            else:
                await self._apply(message, message.seq)
        except ValidationError:
            logger.warning("invalid body in %s from %s", message.type, message.bike_id)
            return False
        return True

    async def _apply_alert(self, message: Envelope, seq: int, reply: Reply | None) -> None:
        now = datetime.now(UTC)
        async with SessionLocal() as session:
            if message.type == MessageType.ALERT_UPDATE:
                await record_update(session, message.bike_id, AlertUpdateBody.model_validate(message.body))
                return
            alert_id = await record_alert(session, message.bike_id, seq, AlertBody.model_validate(message.body), now)
        # Acknowledged only after the alert is committed, so the bike resends until it is safely stored.
        if alert_id is not None and reply is not None:
            await reply(alert_ack(message.bike_id, seq, alert_id, now))

    async def _apply_telemetry(self, message: Envelope) -> None:
        async with SessionLocal() as session:
            raised = await self.cloud.handle(session, message.bike_id, MotionTelemetryBody.model_validate(message.body),
                                             datetime.now(UTC))
        if raised is not None:
            new_command.set()  # the SIREN_ON goes out at once

    async def _apply(self, message: Envelope, seq: int) -> None:
        now = datetime.now(UTC)
        latest = self._latest_status.get(message.bike_id)
        async with SessionLocal() as session:
            if message.type == MessageType.ACK:
                await apply_ack(session, message.bike_id, AckBody.model_validate(message.body), now)
            elif message.type == MessageType.OFFLINE:
                # The Last Will is fixed at connect time, so it is matched by session instead of seq.
                if latest is None or latest[0] == OfflineBody.model_validate(message.body).session_id:
                    await apply_offline(session, message.bike_id)
            elif latest is None or seq > latest[1]:
                state = StateBody.model_validate(message.body)
                await apply_state(session, message.bike_id, state, from_ms(message.issued_at), now)
                self._latest_status[message.bike_id] = (state.session_id, seq)
                if "siren_health" in message.body:  # sent only by bikes with theft detection on
                    await apply_health(session, message.bike_id, HealthBody.model_validate(message.body), now)


async def dispatch_pending(publish: Publish) -> None:
    """Publish every unsent, unexpired MQTT command. An unsent one is retried on the next call."""
    async with SessionLocal() as session:
        pending = await session.execute(
            select(Command, Bike.lock_id)
            .join(Bike, Bike.id == Command.bike_id)
            .where(
                Command.mode == "mqtt",
                Command.type.in_(COMMAND_TYPES),
                Command.delivered_at.is_(None),
                Command.acked_at.is_(None),
                Command.expires_at > datetime.now(UTC),
            )
            .order_by(Command.issued_at)
        )
        for command, bike_code in pending.all():
            qos = settings.unlock_qos if command.type == MessageType.UNLOCK else 1
            await publish(f"bikes/{bike_code}/cmd", encode(build_envelope(command, bike_code)), qos)
            command.delivered_at = datetime.now(UTC)
            await session.commit()


async def send_commands(client: aiomqtt.Client) -> None:
    async def publish(topic: str, payload: bytes, qos: int) -> None:
        await client.publish(topic, payload, qos=qos)

    while True:
        added = new_command.upcoming()
        await dispatch_pending(publish)
        with suppress(TimeoutError):
            await asyncio.wait_for(added.wait(), RETRY_SECONDS)


async def receive_messages(client: aiomqtt.Client, inbox: Inbox) -> None:
    async def reply(envelope: Envelope) -> None:
        await client.publish(f"bikes/{envelope.bike_id}/cmd", encode(envelope), qos=1)

    async for message in client.messages:
        if not isinstance(message.payload, bytes):
            continue
        try:
            await inbox.handle(str(message.topic), message.payload, reply)
        except Exception:  # one failed message must not stop the ones after it
            logger.exception("could not handle a message on %s", message.topic)


def new_client() -> aiomqtt.Client:
    # A persistent session makes the broker keep replies sent while the backend is disconnected.
    return aiomqtt.Client(
        settings.mqtt_host,
        settings.mqtt_port,
        identifier=settings.mqtt_client_id,
        clean_session=False,
        username=BROKER_USER if settings.mqtt_auth else None,
        password=derive_backend_mqtt_password(settings.command_master_key) if settings.mqtt_auth else None,
        tls_params=aiomqtt.TLSParameters(ca_certs=settings.mqtt_ca) if settings.mqtt_ca else None,
    )


async def run_bridge(inbox: Inbox) -> None:
    """Stay connected to the broker until cancelled."""
    while True:
        try:
            async with new_client() as client:
                for kind in TOPIC_TYPES:
                    await client.subscribe(f"bikes/+/{kind}", qos=1)
                async with asyncio.TaskGroup() as tasks:
                    tasks.create_task(send_commands(client))
                    tasks.create_task(receive_messages(client, inbox))
        except* Exception as errors:
            logger.warning("MQTT connection lost, retrying: %s", errors.exceptions)
        await asyncio.sleep(RETRY_SECONDS)
