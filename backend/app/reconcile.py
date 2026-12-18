"""How bike replies, and missing replies, change rides and bikes.

Every change locks the bike row first, like the unlock request, so changes to one bike happen one at a time.
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.commands import add_command, from_ms
from app.config import settings
from app.db import SessionLocal
from app.models import OPEN_RIDE_STATUSES, Bike, Command, Ride, Spot
from app.park import end_ride, is_parking, latest_lock, release_spots
from protocol.bodies import AckBody, AckStatus, LockState, StateBody
from protocol.envelope import MessageType

logger = logging.getLogger(__name__)


async def lock_bike_row(session: AsyncSession, bike_code: str) -> Bike | None:
    return await session.scalar(select(Bike).where(Bike.lock_id == bike_code).with_for_update())


async def start_ride(session: AsyncSession, ride: Ride, opened_at: datetime) -> None:
    ride.status = "active"
    ride.started_at = opened_at
    await release_spots(session, ride.bike_id)  # the bike has left its parking spot


def fail_ride(ride: Ride, bike: Bike) -> None:
    ride.status = "failed"
    if bike.status == "in_ride":
        bike.status = "available"


async def pending_relock(session: AsyncSession, bike: Bike) -> Command | None:
    """The latest unconfirmed LOCK for a bike that was found open after its unlock had failed."""
    if bike.status != "maintenance" or bike.lock_state == LockState.LOCKED:
        return None
    return await session.scalar(
        select(Command)
        .join(Ride, Ride.id == Command.ride_id)
        .where(Command.bike_id == bike.id, Command.type == MessageType.LOCK, Ride.status == "failed")
        .order_by(Command.issued_at.desc())
        .limit(1)
    )


async def relock(session: AsyncSession, bike: Bike, ride: Ride, now: datetime) -> None:
    """Handle a "ghost unlock": the bike opened, but the rider was already told it failed."""
    if await session.scalar(select(Ride.id).where(Ride.bike_id == bike.id, Ride.status.in_(OPEN_RIDE_STATUSES))):
        return  # another rider has claimed the bike since
    if await session.scalar(
        select(Command.cmd_id).where(Command.ride_id == ride.id, Command.type == MessageType.LOCK).limit(1)
    ):
        return  # already being relocked; the sweeper resends until confirmed
    bike.status = "maintenance"
    bike.lock_state = LockState.UNLOCKED
    add_command(session, bike, ride.id, MessageType.LOCK, now)
    logger.warning("ghost unlock on bike %s, ride %s", bike.lock_id, ride.id)


async def apply_ack(session: AsyncSession, bike_code: str, ack: AckBody, now: datetime) -> None:
    bike = await lock_bike_row(session, bike_code)
    command = await session.get(Command, ack.cmd_msg_id)
    if bike is None or command is None or command.bike_id != bike.id:
        logger.warning("ack from %s for a command that is not its own: %s", bike_code, ack.cmd_msg_id)
        return

    relocking = await pending_relock(session, bike)
    first = command.acked_at is None
    if first:
        command.acked_at = now
        command.ack_status = ack.status
        command.lock_ts = from_ms(ack.lock_ts)
        bike.lock_state = ack.state

    ride = await session.get(Ride, command.ride_id) if command.ride_id is not None else None
    if ride is not None and command.type == MessageType.UNLOCK:
        # A "duplicate" ack with an open lock means the first ack was lost.
        opened = ack.status in (AckStatus.OK, AckStatus.DUPLICATE) and ack.state == LockState.UNLOCKED
        if ride.status == "pending_unlock":
            if opened:
                await start_ride(session, ride, from_ms(ack.lock_ts))
            else:
                fail_ride(ride, bike)
        elif ride.status == "failed" and opened:
            await relock(session, bike, ride, now)
    elif ride is not None and command.type == MessageType.LOCK and ride.status == "active":
        # A park request. As with unlocking, a "duplicate" ack means the first one was lost.
        if ack.status in (AckStatus.OK, AckStatus.DUPLICATE) and ack.state == LockState.LOCKED:
            await end_ride(session, ride, bike, from_ms(ack.lock_ts))
        elif first and (newest := await latest_lock(session, ride.id)) and newest.cmd_id == command.cmd_id:
            await release_spots(session, bike.id)  # rejected, so the rider can try again at once
    elif first and relocking and command.ride_id == relocking.ride_id and ack.state == LockState.LOCKED:
        bike.status = "available"
    elif first and command.type == MessageType.RELEASE and ack.status == AckStatus.OK and bike.status == "frozen":
        # The bike has unfrozen itself. Another open theft alert keeps it frozen here too.
        from app.alerts import has_open_freezing_alert

        if not await has_open_freezing_alert(session, bike.id):
            bike.status = "available"
    await session.commit()


async def apply_state(
    session: AsyncSession, bike_code: str, state: StateBody, reported_at: datetime, now: datetime
) -> None:
    bike = await lock_bike_row(session, bike_code)
    if bike is None:
        return

    relocking = await pending_relock(session, bike)
    bike.lock_state = state.lock_state
    if state.lock_state == LockState.LOCKED and bike.status == "in_ride":
        from app.alerts import end_ride_on_theft

        if await end_ride_on_theft(session, bike, reported_at):
            await session.commit()
            return
    if state.lock_state == LockState.LOCKED and relocking:
        bike.status = "available"
    elif state.last_cmd_msg_id is not None:
        command = await session.get(Command, state.last_cmd_msg_id)
        if command and command.bike_id == bike.id and command.ride_id:
            ride = await session.get_one(Ride, command.ride_id)
            # If the ack was lost, the report time is the closest known time the lock moved.
            if command.type == MessageType.UNLOCK and state.lock_state == LockState.UNLOCKED:
                if ride.status == "pending_unlock":
                    await start_ride(session, ride, reported_at)
                elif ride.status == "failed":
                    await relock(session, bike, ride, now)
            elif command.type == MessageType.LOCK and state.lock_state == LockState.LOCKED:
                if ride.status == "active":
                    await end_ride(session, ride, bike, reported_at)
    await session.commit()


async def apply_offline(session: AsyncSession, bike_code: str) -> None:
    bike = await lock_bike_row(session, bike_code)
    if bike is None:
        return
    bike.lock_state = "offline"
    await session.commit()


async def fail_overdue_unlocks(now: datetime) -> None:
    deadline = now - timedelta(seconds=settings.ack_grace_seconds)
    async with SessionLocal() as session:
        overdue = await session.execute(
            select(Ride.id, Bike.lock_id)
            .join(Bike, Bike.id == Ride.bike_id)
            .join(Command, and_(Command.ride_id == Ride.id, Command.type == MessageType.UNLOCK))
            .where(Ride.status == "pending_unlock", Command.expires_at < deadline)
        )
    for ride_id, bike_code in overdue.all():
        async with SessionLocal() as session:
            bike = await lock_bike_row(session, bike_code)
            ride = await session.get_one(Ride, ride_id)
            # An ack may have arrived between the query above and taking the row lock.
            if bike is not None and ride.status == "pending_unlock":
                fail_ride(ride, bike)
                await session.commit()


async def release_unanswered_parks(now: datetime) -> None:
    """Free the held spot when a bike has not locked in time. The ride stays active."""
    deadline = now - timedelta(seconds=settings.ack_grace_seconds)
    async with SessionLocal() as session:
        waiting = await session.execute(
            select(Ride.id, Bike.lock_id)
            .join(Bike, Bike.id == Ride.bike_id)
            .join(Spot, and_(Spot.id == Ride.end_spot_id, Spot.occupied_by_bike_id == Ride.bike_id))
            .where(Ride.status == "active")
        )
    for ride_id, bike_code in waiting.all():
        async with SessionLocal() as session:
            bike = await lock_bike_row(session, bike_code)
            ride = await session.get_one(Ride, ride_id)
            if bike is None or ride.status != "active" or not await is_parking(session, ride):
                continue
            command = await latest_lock(session, ride.id)
            if command and command.expires_at < deadline:
                await release_spots(session, bike.id)
                await session.commit()


async def resend_relocks(now: datetime) -> None:
    async with SessionLocal() as session:
        codes = await session.scalars(
            select(Bike.lock_id).where(Bike.status == "maintenance", Bike.lock_state != LockState.LOCKED)
        )
    for bike_code in codes.all():
        async with SessionLocal() as session:
            bike = await lock_bike_row(session, bike_code)
            command = await pending_relock(session, bike) if bike else None
            if bike and command and command.ride_id and command.expires_at <= now:
                add_command(session, bike, command.ride_id, MessageType.LOCK, now)
                await session.commit()


async def sweep(now: datetime) -> None:
    await fail_overdue_unlocks(now)
    await release_unanswered_parks(now)
    await resend_relocks(now)
    from app.alerts import raise_contact_lost, resend_operator_commands  # imported here: app.alerts imports this module

    await raise_contact_lost(now)
    await resend_operator_commands(now)


async def run_sweeper() -> None:
    """Sweep every second until cancelled. Runs even while the broker is unreachable."""
    while True:
        try:
            await sweep(datetime.now(UTC))
        except Exception:
            logger.exception("sweep failed")
        await asyncio.sleep(1)
