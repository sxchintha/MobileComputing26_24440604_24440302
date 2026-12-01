"""Seed development data. Run with `uv run python -m app.seed` after `alembic upgrade head`."""

import asyncio
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import hash_password
from app.db import SessionLocal, engine
from app.models import Bike, Plan, Spot, User

# South-west corner of the spot grid; spots extend north and east from here.
ORIGIN_LAT, ORIGIN_LON = 6.90229808309589, 79.8611393067421
SPOT_SPACING_DEG = 0.0009  # about 100 m

BIKE_COUNT = 20
EMPTY_SPOT_COUNT = 10

# Development-only test riders.
TEST_PASSWORD = "rider-pass"
TEST_RIDERS = {"rider1@example.com": 100_000, "rider2@example.com": 0}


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

    await session.commit()


async def main() -> None:
    async with SessionLocal() as session:
        if await session.scalar(select(func.count()).select_from(Plan)):
            print("Database already seeded; skipping.")
        else:
            await seed(session)
            print(f"Seeded 3 plans, {len(TEST_RIDERS)} riders, {BIKE_COUNT} bikes, {BIKE_COUNT + EMPTY_SPOT_COUNT} spots.")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
