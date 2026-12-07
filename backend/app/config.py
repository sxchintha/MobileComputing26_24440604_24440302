from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    # Real environment variables override the file; extra="ignore" skips the Compose-only variables.
    model_config = SettingsConfigDict(env_prefix="BACKEND_", env_file=ROOT_ENV_FILE, extra="ignore")

    database_url: str
    jwt_secret: str
    token_ttl_hours: int = 24
    command_ttl_seconds: int = 30
    command_master_key: str
    command_signing: bool = True
    # How long after a command expires the backend still waits for its acknowledgement.
    ack_grace_seconds: int = 5
    unlock_qos: int = Field(1, ge=0, le=1)
    # How far the bike may be from the spot it parks in. Unset skips the check until bikes report GPS.
    park_radius_m: float | None = Field(None, gt=0)
    mqtt_host: str = "localhost"
    mqtt_port: int = 1883
    mqtt_client_id: str = "bikeshare-backend"
    # Log in to the broker as BACKEND_MQTT_USER. Needed when the broker is not in its open mode.
    mqtt_auth: bool = False
    # CA certificate that signed the broker's certificate. Setting it turns TLS on.
    mqtt_ca: str = ""


settings = Settings()
