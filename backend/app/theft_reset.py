"""Development only: put a bike back to normal after a theft test, without operator actions.

`uv run python -m app.theft_reset B001` closes the bike's open alerts, ends any test ride on it (no fare), and makes
it available again.
The bike's own saved state (frozen, unacknowledged alerts) is cleared separately: see `make theft-reset`.
"""

import asyncio
import sys
from datetime import UTC, datetime

from sqlalchemy import select, update

from app.db import SessionLocal, engine
from app.models import OPEN_ALERT_STATUSES, OPEN_RIDE_STATUSES, Alert, Bike, Ride, Spot


async def reset(bike_code: str) -> None:
    async with SessionLocal() as session:
        bike = await session.scalar(select(Bike).where(Bike.lock_id == bike_code).with_for_update())
        if bike is None:
            raise SystemExit(f"unknown bike {bike_code}")
        closed = await session.execute(
            update(Alert)
            .where(Alert.bike_id == bike.id, Alert.status.in_(OPEN_ALERT_STATUSES))
            .values(status="resolved", closed_at=datetime.now(UTC))
        )
        rides = await session.execute(
            update(Ride)
            .where(Ride.bike_id == bike.id, Ride.status.in_(OPEN_RIDE_STATUSES))
            .values(status="ended", ended_at=datetime.now(UTC), fare_cents=0)
        )
        if bike.status in ("frozen", "in_ride", "maintenance"):
            bike.status = "available"
        # Forget the last heartbeat, so a bike restarted without theft detection is not reported as contact lost.
        bike.last_heartbeat_at = None
        # Back in its seeded spot, if that spot is free.
        spot = await session.scalar(select(Spot).where(Spot.qr_code == f"SPOT-{bike_code[1:]}"))
        if spot is not None and spot.occupied_by_bike_id is None:
            spot.occupied_by_bike_id = bike.id
            bike.last_lat, bike.last_lon = spot.lat, spot.lon
        await session.commit()
        print(f"{bike_code}: {closed.rowcount} alert(s) closed, {rides.rowcount} ride(s) ended, status {bike.status}")


async def run(bike_code: str) -> None:
    try:
        await reset(bike_code)
    finally:
        await engine.dispose()


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("usage: python -m app.theft_reset B001")
    asyncio.run(run(sys.argv[1]))


if __name__ == "__main__":
    main()
