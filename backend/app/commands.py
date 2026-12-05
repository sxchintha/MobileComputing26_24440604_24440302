"""Commands waiting to go to bikes. The `commands` table is the outbox for every delivery mode."""

import asyncio
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import Bike, Command
from protocol.envelope import Envelope, MessageType, derive_bike_key, sign

class Signal:
    """Wakes everyone waiting for it. Take `upcoming()` before reading, so nothing set meanwhile is missed."""

    def __init__(self) -> None:
        self._event = asyncio.Event()

    def upcoming(self) -> asyncio.Event:
        return self._event

    def set(self) -> None:
        self._event.set()
        self._event = asyncio.Event()


# Set after committing a new command, so it is sent without waiting for the next look at the table.
new_command = Signal()


def to_ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def from_ms(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, UTC)


def add_command(
    session: AsyncSession, bike: Bike, ride_id: int, type: MessageType, now: datetime
) -> None:
    session.add(
        Command(
            bike_id=bike.id,
            ride_id=ride_id,
            type=type,
            mode=bike.delivery_mode,
            issued_at=now,
            expires_at=now + timedelta(seconds=settings.command_ttl_seconds),
        )
    )


def build_envelope(command: Command, bike_code: str) -> Envelope:
    """The message for an UNLOCK or LOCK command."""
    message = Envelope(
        msg_id=command.cmd_id,
        bike_id=bike_code,
        dir="down",
        type=MessageType(command.type),
        issued_at=to_ms(command.issued_at),
        expires_at=to_ms(command.expires_at),
        body={"ride_id": command.ride_id},
    )
    if not settings.command_signing:
        return message
    return sign(message, derive_bike_key(settings.command_master_key, bike_code))
