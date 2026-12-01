from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    # Real environment variables override the file; extra="ignore" skips the Compose-only variables.
    model_config = SettingsConfigDict(env_prefix="BACKEND_", env_file=ROOT_ENV_FILE, extra="ignore")

    database_url: str
    jwt_secret: str
    token_ttl_hours: int = 24
    command_ttl_seconds: int = 30


settings = Settings()
