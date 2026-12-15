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
    end_reason: str | None = None  # "system_theft", or None when the rider parked
    flagged_for_review: bool = False


class GeofenceOut(BaseModel):
    version: int
    name: str
    polygon: list[list[float]]  # [[lat, lon], ...]
    margin_m: float


class AlertActionIn(BaseModel):
    reason: str | None = None


class AlertOut(BaseModel):
    id: int
    bike: str  # the bike's code, e.g. B001
    type: str
    status: str
    decided_on: str
    rule: str | None
    ride_id: int | None
    detected_at: datetime
    received_at: datetime
    lat: float | None
    lon: float | None
    distance_m: float | None
    siren_on: bool
    closed_at: datetime | None
