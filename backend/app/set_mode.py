"""Choose how a bike's commands are delivered: `uv run python -m app.set_mode B001 poll`."""

import asyncio
import sys

from sqlalchemy import select

from app.db import SessionLocal, engine
from app.models import Bike

MODES = ("mqtt", "poll", "longpoll")


async def set_mode(bike_code: str, mode: str) -> None:
    async with SessionLocal() as session:
        bike = await session.scalar(select(Bike).where(Bike.lock_id == bike_code))
        if bike is None:
            raise SystemExit(f"unknown bike {bike_code}")
        bike.delivery_mode = mode
        await session.commit()


async def run(bike_code: str, mode: str) -> None:
    try:
        await set_mode(bike_code, mode)
    finally:
        await engine.dispose()


def main() -> None:
    if len(sys.argv) != 3 or sys.argv[2] not in MODES:
        raise SystemExit(f"usage: python -m app.set_mode BIKE_ID {'|'.join(MODES)}")
    asyncio.run(run(sys.argv[1], sys.argv[2]))


if __name__ == "__main__":
    main()
