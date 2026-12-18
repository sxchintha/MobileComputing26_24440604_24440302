"""HTTP for bikes in polling and long-polling mode. The bodies are the same envelopes as over MQTT."""

import asyncio
import hmac
from contextlib import suppress
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select

from app.commands import COMMAND_TYPES, build_envelope, new_command
from app.config import settings
from app.db import SessionLocal
from app.models import Bike, Command
from protocol.envelope import MessageType, derive_bike_key, derive_bike_token, encode

MAX_WAIT_SECONDS = 30
# A held request also looks at the table this often, for commands added without a signal (relocks).
RECHECK_SECONDS = 1


def authenticate_bike(bike_id: str, creds: Annotated[HTTPAuthorizationCredentials, Depends(HTTPBearer())]) -> None:
    token = derive_bike_token(derive_bike_key(settings.command_master_key, bike_id))
    if not hmac.compare_digest(creds.credentials.encode(), token.encode()):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid_token")


router = APIRouter(prefix="/bikes/{bike_id}", dependencies=[Depends(authenticate_bike)])


async def take_pending(bike_code: str) -> list[bytes]:
    """The bike's unanswered, unexpired commands, oldest first, noting when each was first handed over."""
    now = datetime.now(UTC)
    # Its own short session: a held request must not keep a database connection while it waits.
    async with SessionLocal() as session:
        pending = await session.scalars(
            select(Command)
            .join(Bike, Bike.id == Command.bike_id)
            .where(
                Bike.lock_id == bike_code,
                Command.mode.in_(("poll", "longpoll")),
                Command.type.in_(COMMAND_TYPES),
                Command.acked_at.is_(None),
                Command.expires_at > now,
            )
            .order_by(Command.issued_at)
        )
        envelopes = []
        for command in pending:
            command.delivered_at = command.delivered_at or now
            envelopes.append(encode(build_envelope(command, bike_code)))
        await session.commit()
    return envelopes


@router.get("/commands")
async def commands(bike_id: str, wait: Annotated[float, Query(ge=0, le=MAX_WAIT_SECONDS)] = 0) -> Response:
    """With `wait`, hold the request until a command is pending or that many seconds pass."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait
    while True:
        added = new_command.upcoming()
        envelopes = await take_pending(bike_id)
        remaining = deadline - loop.time()
        if envelopes or remaining <= 0:
            break
        with suppress(TimeoutError):
            await asyncio.wait_for(added.wait(), min(remaining, RECHECK_SECONDS))
    # Joined as encoded, so each envelope is exactly what was signed.
    return Response(b'{"commands":[' + b",".join(envelopes) + b"]}", media_type="application/json")


async def receive(request: Request, bike_id: str, kind: str) -> None:
    if not await request.app.state.inbox.handle(f"bikes/{bike_id}/{kind}", await request.body()):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid_message")


@router.post("/acks", status_code=status.HTTP_204_NO_CONTENT)
async def acks(bike_id: str, request: Request) -> None:
    await receive(request, bike_id, "ack")


@router.post("/status", status_code=status.HTTP_204_NO_CONTENT)
async def report_status(bike_id: str, request: Request) -> None:
    await receive(request, bike_id, "status")


@router.post("/alerts")
async def alerts(bike_id: str, request: Request) -> Response:
    """ALERT and ALERT_UPDATE from a polling bike. ALERT_ACKs come back in the response."""
    replies: list[bytes] = []

    async def reply(envelope) -> None:
        replies.append(encode(envelope))

    if not await request.app.state.inbox.handle(f"bikes/{bike_id}/alert", await request.body(), reply):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid_message")
    return Response(b'{"replies":[' + b",".join(replies) + b"]}", media_type="application/json")


@router.post("/telemetry")
async def telemetry(bike_id: str, request: Request) -> Response:
    """MOTION_TELEMETRY from a polling bike in cloud detection mode."""
    if not await request.app.state.inbox.handle(f"bikes/{bike_id}/telemetry", await request.body()):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid_message")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
