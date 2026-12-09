"""Run one bike. Run with `uv run python -m bike_simulator`; settings come from BIKE_* variables."""

import asyncio
import logging
from contextlib import suppress
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from bike_simulator import connection, polling
from bike_simulator.bike import Bike
from protocol.envelope import derive_bike_mqtt_password


class BikeSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BIKE_")

    id: str
    # This bike's own key, not the backend's master key.
    key: str = ""
    signing: bool = True
    # Must match the bike's delivery_mode in the database, which decides where its commands go.
    mode: Literal["mqtt", "poll", "longpoll"] = "mqtt"
    poll_seconds: float = Field(5, gt=0)
    api_url: str = "http://localhost:8000"
    # CA certificate that signed the backend's certificate, for an https api_url.
    api_ca: str = ""
    mqtt_host: str = "localhost"
    mqtt_port: int = 1883
    # Log in to the broker as this bike, with a password derived from its key.
    mqtt_auth: bool = False
    # CA certificate that signed the broker's certificate. Setting it turns TLS on.
    mqtt_ca: str = ""
    # How often the bike checks an idle MQTT connection. Shorter finds a broken one sooner and costs more traffic.
    mqtt_keepalive: int = Field(60, gt=0)
    state_file: Path | None = None


async def connect(bike: Bike, settings: BikeSettings) -> None:
    if settings.mode == "mqtt":
        broker = connection.Broker(
            settings.mqtt_host,
            settings.mqtt_port,
            username=settings.id if settings.mqtt_auth else None,
            password=derive_bike_mqtt_password(settings.key) if settings.mqtt_auth else None,
            ca_certs=settings.mqtt_ca or None,
            keepalive=settings.mqtt_keepalive,
        )
        await connection.run(bike, broker)
        return
    async with polling.client_for(settings.api_url, settings.key, settings.api_ca or None) as client:
        await polling.run(bike, client, settings.poll_seconds if settings.mode == "poll" else None)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # httpx logs every request at INFO, which a polling bike would repeat every few seconds.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = BikeSettings()
    if not settings.key and (settings.signing or settings.mode != "mqtt" or settings.mqtt_auth):
        raise SystemExit("BIKE_KEY is required for signing, the HTTP modes and broker login")
    state_file = settings.state_file or Path(".bike-state") / f"{settings.id}.json"
    bike = Bike(settings.id, settings.key if settings.signing else None, state_file)
    with suppress(KeyboardInterrupt):
        asyncio.run(connect(bike, settings))


if __name__ == "__main__":
    main()
