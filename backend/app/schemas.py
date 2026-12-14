from datetime import datetime

from pydantic import BaseModel, ConfigDict


class LoginIn(BaseModel):
    email: str
    password: str


class TokenOut(BaseModel):
    token: str


class MeOut(BaseModel):
    email: str
    wallet_cents: int
    active_package: str | None
    role: str = "rider"


class UnlockIn(BaseModel):
    bike_qr: str


class ParkIn(BaseModel):
    spot_qr: str


class RideOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    bike_id: int
    status: str
    requested_at: datetime
    started_at: datetime | None
    ended_at: datetime | None
    fare_cents: int | None


class GeofenceOut(BaseModel):
    version: int
    name: str
    polygon: list[list[float]]  # [[lat, lon], ...]
    margin_m: float
