"""Run one bike. Run with `uv run python -m bike_simulator`; settings come from BIKE_* variables."""

import asyncio
import logging
from contextlib import suppress
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from bike_simulator import connection, polling, sensors
from bike_simulator.bike import Bike
from bike_simulator.theft import TheftUnit, load_area
from protocol.envelope import derive_bike_mqtt_password
from theft_detection.detector import Config, Rule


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
    # Theft detection. Off by default, so runs that don't ask for it send exactly the traffic they did before.
    theft: bool = False
    detection_rule: Literal["gps_only", "fusion"] = "fusion"
    # edge: the bike decides. cloud: it streams its samples and the backend decides.
    detection_mode: Literal["edge", "cloud"] = "edge"
    # A scenario id from experiments/data/exp2/scenarios, or a short name (theft, tow, knock, wind, jump, drift).
    scenario: str = ""
    scenario_dir: Path = Path(__file__).resolve().parents[2] / "experiments" / "data" / "exp2" / "scenarios"
    scenario_speed: float = Field(1.0, gt=0)
    # Experiment 2: feed the scenario up to this time at once, then replay in real time.
    scenario_skip: float = Field(0.0, ge=0)
    # Where the bike is parked: Spot 1 by default, where B001 is seeded.
    home_lat: float = 6.90229808309589
    home_lon: float = 79.8611393067421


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
        asyncio.run(start(bike, settings, state_file))


async def start(bike: Bike, settings: BikeSettings, state_file: Path) -> None:
    if not (settings.theft or settings.scenario):
        await connect(bike, settings)
        return
    unit = theft_unit(bike, settings, state_file)
    # Detection runs on its own, so the siren still sounds while the connection is down.
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(unit.run())
        tasks.create_task(connect(bike, settings))


def theft_unit(bike: Bike, settings: BikeSettings, state_file: Path) -> TheftUnit:
    home = (settings.home_lat, settings.home_lon)
    area, margin = load_area(settings.api_url, state_file.with_suffix(".area.json"), settings.api_ca or None)
    config = Config(rule=Rule(settings.detection_rule), service_area=area,
                    **({"geofence_margin_m": margin} if margin is not None else {}))
    centre = (sum(p[0] for p in area) / len(area), sum(p[1] for p in area) / len(area)) if area else None
    scenario = sensors.load(settings.scenario, settings.scenario_dir, home, centre) if settings.scenario else None
    logging.getLogger(__name__).info("theft detection on: %s, rule %s, scenario %s", settings.detection_mode,
                                     settings.detection_rule, scenario.id if scenario else "none")
    return TheftUnit(bike, config, home, scenario, settings.scenario_speed, mode=settings.detection_mode,
                     skip_s=settings.scenario_skip)


if __name__ == "__main__":
    main()
