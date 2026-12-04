"""Run one bike. Run with `uv run python -m bike_simulator`; settings come from BIKE_* variables."""

import asyncio
import logging
from contextlib import suppress
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

from bike_simulator.bike import Bike
from bike_simulator.connection import run


class BikeSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BIKE_")

    id: str
    # This bike's own key, not the backend's master key.
    key: str = ""
    signing: bool = True
    mqtt_host: str = "localhost"
    mqtt_port: int = 1883
    state_file: Path | None = None


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = BikeSettings()
    if settings.signing and not settings.key:
        raise SystemExit("BIKE_KEY is required while signing is on")
    state_file = settings.state_file or Path(".bike-state") / f"{settings.id}.json"
    bike = Bike(settings.id, settings.key if settings.signing else None, state_file)
    with suppress(KeyboardInterrupt):
        asyncio.run(run(bike, settings.mqtt_host, settings.mqtt_port))


if __name__ == "__main__":
    main()
