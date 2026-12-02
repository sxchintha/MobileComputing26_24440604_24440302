from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import Bike, Command, Plan, Ride, User, UserPackage
from protocol.envelope import MessageType


async def active_pass(session: AsyncSession, user: User, now: datetime) -> Plan | None:
    return await session.scalar(
        select(Plan)
        .join(UserPackage, UserPackage.plan_id == Plan.id)
        .where(UserPackage.user_id == user.id, UserPackage.starts_at <= now, UserPackage.ends_at > now)
        .limit(1)
    )


async def is_eligible(session: AsyncSession, user: User, now: datetime) -> bool:
    if await active_pass(session, user, now):
        return True
    unlock_fee = await session.scalar(select(Plan.price_cents).where(Plan.kind == "per_ride").limit(1))
    return unlock_fee is not None and user.wallet_cents >= unlock_fee


async def request_unlock(session: AsyncSession, user: User, bike_qr: str) -> Ride:
    """Claim the bike, open a ride and queue its unlock command in one transaction."""
    now = datetime.now(UTC)

    # The row lock makes concurrent unlocks of the same bike wait here, so only one sees it available.
    bike = await session.scalar(select(Bike).where(Bike.qr_code == bike_qr).with_for_update())
    if bike is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "bike_not_found")
    if bike.status != "available":
        raise HTTPException(status.HTTP_409_CONFLICT, "bike_unavailable")
    if not await is_eligible(session, user, now):
        raise HTTPException(status.HTTP_402_PAYMENT_REQUIRED, "no_package_or_balance")

    bike.status = "in_ride"
    ride = Ride(user_id=user.id, bike_id=bike.id, status="pending_unlock", requested_at=now)
    session.add(ride)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "ride_already_open")

    session.add(
        Command(
            bike_id=bike.id,
            ride_id=ride.id,
            type=MessageType.UNLOCK,
            mode=bike.delivery_mode,
            issued_at=now,
            expires_at=now + timedelta(seconds=settings.command_ttl_seconds),
        )
    )
    await session.commit()
    return ride
