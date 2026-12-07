"""Write the broker's password file: `uv run python -m app.broker_users`. Run `make broker-users` to include the bikes in the database."""

import asyncio
import base64
import hashlib
import os
from pathlib import Path

from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal, engine
from app.models import Bike
from app.mqtt import BROKER_USER
from protocol.envelope import derive_backend_mqtt_password, derive_bike_key, derive_bike_mqtt_password

PASSWORD_FILE = Path(__file__).resolve().parents[2] / "docker" / "mosquitto" / "passwd"
# Mosquitto's own settings for its PBKDF2-SHA512 hashes ($7$).
ITERATIONS = 101


def hash_password(password: str, salt: bytes | None = None) -> str:
    """Hash a password in the format of Mosquitto's password file."""
    salt = salt or os.urandom(12)
    digest = hashlib.pbkdf2_hmac("sha512", password.encode(), salt, ITERATIONS)
    return f"$7${ITERATIONS}${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def password_lines(bike_ids: list[str]) -> list[str]:
    logins = {BROKER_USER: derive_backend_mqtt_password(settings.command_master_key)}
    for bike_id in bike_ids:
        bike_key = derive_bike_key(settings.command_master_key, bike_id)
        logins[bike_id] = derive_bike_mqtt_password(bike_key)
    return [f"{user}:{hash_password(password)}" for user, password in logins.items()]


async def main() -> None:
    try:
        async with SessionLocal() as session:
            bike_ids = list(await session.scalars(select(Bike.lock_id).order_by(Bike.lock_id)))
    finally:
        await engine.dispose()
    PASSWORD_FILE.write_text("\n".join(password_lines(bike_ids)) + "\n")
    print(f"wrote {PASSWORD_FILE.name} for the backend and {len(bike_ids)} bikes")


if __name__ == "__main__":
    asyncio.run(main())
