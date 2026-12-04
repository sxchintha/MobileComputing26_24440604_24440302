"""Ending a ride: the park request, the spot it holds and the fare.

A park request is waiting while the spot in `ride.end_spot_id` is held for the ride's bike. The hold
is dropped if the bike does not lock, but `end_spot_id` is kept in case its reply is only late.
"""

import logging
import math
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.commands import add_command, new_command
from app.config import settings
from app.models import Bike, Command, Plan, Ride, Spot, User, WalletTransaction
from app.unlock import active_pass
from protocol.envelope import MessageType

logger = logging.getLogger(__name__)

EARTH_RADIUS_M = 6_371_000


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle (haversine) distance."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    half_chord = (
        math.sin((phi2 - phi1) / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    )
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(half_chord))


def per_ride_fare_cents(plan: Plan, duration: timedelta) -> int:
    started_minutes = max(0, math.ceil(duration / timedelta(minutes=1)))
    return plan.price_cents + plan.per_minute_cents * started_minutes


def check_distance(bike: Bike, spot: Spot) -> None:
    """Compare the bike's own last GPS fix, not the rider's phone, with the spot."""
    if settings.park_radius_m is None:
        return
    if bike.last_lat is None or bike.last_lon is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "no_bike_position")
    if distance_m(bike.last_lat, bike.last_lon, spot.lat, spot.lon) > settings.park_radius_m:
        raise HTTPException(status.HTTP_409_CONFLICT, "too_far")


async def is_parking(session: AsyncSession, ride: Ride) -> bool:
    if ride.end_spot_id is None:
        return False
    spot = await session.get_one(Spot, ride.end_spot_id)
    return spot.occupied_by_bike_id == ride.bike_id


async def latest_lock(session: AsyncSession, ride_id: int) -> Command | None:
    return await session.scalar(
        select(Command)
        .where(Command.ride_id == ride_id, Command.type == MessageType.LOCK)
        .order_by(Command.issued_at.desc())
        .limit(1)
    )


async def release_spots(session: AsyncSession, bike_id: int) -> None:
    await session.execute(update(Spot).where(Spot.occupied_by_bike_id == bike_id).values(occupied_by_bike_id=None))


async def request_park(session: AsyncSession, user: User, ride_id: int, spot_qr: str) -> Ride:
    """Check the spot, hold it for this ride and queue the lock command in one transaction."""
    now = datetime.now(UTC)
    ride = await session.get(Ride, ride_id)
    if ride is None or ride.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "ride_not_found")

    # The bike row is locked first, as everywhere that changes a bike's ride; then the ride is re-read.
    bike = await session.get_one(Bike, ride.bike_id, with_for_update=True)
    await session.refresh(ride)
    if ride.status != "active":
        raise HTTPException(status.HTTP_409_CONFLICT, "ride_not_active")

    # The row lock makes another rider asking for this spot wait, so only one can hold it.
    spot = await session.scalar(select(Spot).where(Spot.qr_code == spot_qr).with_for_update())
    if spot is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "spot_not_found")
    if await is_parking(session, ride):
        if ride.end_spot_id != spot.id:
            raise HTTPException(status.HTTP_409_CONFLICT, "park_in_progress")
        return ride  # a repeated request for the same spot
    if spot.occupied_by_bike_id not in (None, bike.id):
        raise HTTPException(status.HTTP_409_CONFLICT, "spot_occupied")
    check_distance(bike, spot)

    await release_spots(session, bike.id)
    spot.occupied_by_bike_id = bike.id
    ride.end_spot_id = spot.id
    add_command(session, bike, ride.id, MessageType.LOCK, now)
    await session.commit()
    new_command.set()
    return ride


async def end_ride(session: AsyncSession, ride: Ride, bike: Bike, locked_at: datetime) -> None:
    """The bike has locked: close the ride, settle the spot and charge. The caller holds the bike row."""
    spot = await session.get_one(Spot, ride.end_spot_id, with_for_update=True)
    if spot.occupied_by_bike_id in (None, bike.id):
        spot.occupied_by_bike_id = bike.id
        bike.status = "available"
    else:
        # The reply came after the hold was dropped, and another bike has taken the spot.
        ride.end_spot_id = None
        bike.status = "maintenance"
        logger.warning("bike %s locked at a spot that is now taken, ride %s", bike.lock_id, ride.id)
    ride.status = "ended"
    ride.ended_at = locked_at
    await charge(session, ride, locked_at)


async def charge(session: AsyncSession, ride: Ride, ended_at: datetime) -> None:
    # FOR NO KEY UPDATE: a plain FOR UPDATE could deadlock with the same rider's next unlock.
    user = await session.get_one(User, ride.user_id, with_for_update={"key_share": True})
    if await active_pass(session, user, ride.requested_at):
        ride.fare_cents = 0
        return
    plan = (await session.scalars(select(Plan).where(Plan.kind == "per_ride").limit(1))).one()
    ride.fare_cents = per_ride_fare_cents(plan, ended_at - (ride.started_at or ended_at))
    # The wallet cannot go negative; fare_cents still records what the ride cost.
    taken = min(ride.fare_cents, user.wallet_cents)
    if taken:
        user.wallet_cents -= taken
        session.add(WalletTransaction(user_id=user.id, amount_cents=-taken, reason="ride", ride_id=ride.id))
