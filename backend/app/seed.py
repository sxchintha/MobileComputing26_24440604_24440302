"""Seed development data. Run with `uv run python -m app.seed` after `alembic upgrade head`."""

import asyncio
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import hash_password
from app.db import SessionLocal, engine
from app.models import Bike, Geofence, Plan, Spot, User

# South-west corner of the spot grid; spots extend north and east from here.
ORIGIN_LAT, ORIGIN_LON = 6.90229808309589, 79.8611393067421
SPOT_SPACING_DEG = 0.0009  # about 100 m

BIKE_COUNT = 20
EMPTY_SPOT_COUNT = 10

# Development-only test riders.
TEST_PASSWORD = "rider-pass"
TEST_RIDERS = {"rider1@example.com": 100_000, "rider2@example.com": 0}


# Development-only operator, for the operator dashboard and alert actions.
OPERATOR_EMAIL = "operator@example.com"
OPERATOR_PASSWORD = "operator-pass"

# Service area: the spot grid plus about 150 m on every side, with the north-east corner cut off.
# Margin: at least the p95 GPS drift from Experiment 2 (7.4 m); 15 m gave no false boundary alarms.
AREA_BUFFER_DEG = 0.00135
AREA_CORNER_CUT_DEG = 0.0009
GEOFENCE_MARGIN_M = 15.0


def service_area() -> list[list[float]]:
    south, west = ORIGIN_LAT - AREA_BUFFER_DEG, ORIGIN_LON - AREA_BUFFER_DEG
    north = ORIGIN_LAT + 4 * SPOT_SPACING_DEG + AREA_BUFFER_DEG
    east = ORIGIN_LON + 5 * SPOT_SPACING_DEG + AREA_BUFFER_DEG
    cut = AREA_CORNER_CUT_DEG
    return [[south, west], [south, east], [north - cut, east], [north, east - cut], [north, west]]


def lock_id(n: int) -> str:
    return f"B{n:03d}"


async def seed(session: AsyncSession) -> None:
    session.add_all(
        [
            Plan(name="Pay per ride", kind="per_ride", price_cents=5_000, per_minute_cents=500),
            Plan(name="Day pass", kind="pass", price_cents=50_000, duration=timedelta(days=1)),
            Plan(name="Monthly pass", kind="pass", price_cents=300_000, duration=timedelta(days=30)),
        ]
    )
    session.add_all(
        User(email=email, password_hash=hash_password(TEST_PASSWORD), wallet_cents=cents)
        for email, cents in TEST_RIDERS.items()
    )

    for i in range(BIKE_COUNT + EMPTY_SPOT_COUNT):
        row, col = divmod(i, 6)
        lat, lon = ORIGIN_LAT + row * SPOT_SPACING_DEG, ORIGIN_LON + col * SPOT_SPACING_DEG
        spot = Spot(qr_code=f"SPOT-{i + 1:03d}", name=f"Spot {i + 1}", lat=lat, lon=lon)
        if i < BIKE_COUNT:
            bike = Bike(qr_code=f"BIKE-{lock_id(i + 1)}", lock_id=lock_id(i + 1), last_lat=lat, last_lon=lon)
            session.add(bike)
            await session.flush()
            spot.occupied_by_bike_id = bike.id
        session.add(spot)

    await session.flush()
    await seed_theft_detection(session)
    await session.commit()


async def seed_theft_detection(session: AsyncSession) -> bool:
    """Add the operator and the service area if they are missing. True if anything was added."""
    added = False
    if await session.scalar(select(User).where(User.email == OPERATOR_EMAIL)) is None:
        session.add(User(email=OPERATOR_EMAIL, password_hash=hash_password(OPERATOR_PASSWORD), role="operator"))
        added = True
    if await session.scalar(select(func.count()).select_from(Geofence)) == 0:
        session.add(Geofence(version=1, name="Colombo central", polygon=service_area(), margin_m=GEOFENCE_MARGIN_M, active=True))
        added = True
    return added


async def main() -> None:
    async with SessionLocal() as session:
        if await session.scalar(select(func.count()).select_from(Plan)):
            if await seed_theft_detection(session):
                await session.commit()
                print("Database already seeded; added the operator and service area.")
            else:
                print("Database already seeded; skipping.")
        else:
            await seed(session)
            print(
                f"Seeded 3 plans, {len(TEST_RIDERS)} riders, 1 operator, {BIKE_COUNT} bikes, "
                f"{BIKE_COUNT + EMPTY_SPOT_COUNT} spots, 1 service area."
            )
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
