"""Bodies of the messages a bike sends, shared by the backend and the bike simulator."""

import uuid
from enum import StrEnum

from pydantic import BaseModel


class AckStatus(StrEnum):
    OK = "ok"
    EXPIRED = "expired"
    DUPLICATE = "duplicate"
    BAD_SIG = "bad_sig"
    REJECTED_FROZEN = "rejected_frozen"
    REJECTED = "rejected"


class LockState(StrEnum):
    LOCKED = "locked"
    UNLOCKED = "unlocked"


class AckBody(BaseModel):
    cmd_msg_id: uuid.UUID
    status: AckStatus
    lock_ts: int
    state: LockState


class StateBody(BaseModel):
    """STATE and HEARTBEAT. The theft feature's extra fields are ignored here."""

    lock_state: LockState
    last_cmd_msg_id: uuid.UUID | None = None
    session_id: str


class OfflineBody(BaseModel):
    session_id: str


# --- Theft detection -----------------------------------------------------------------------------


class AlertType(StrEnum):
    MOTION_THEFT = "motion_theft"
    GEOFENCE_EXIT_PARKED = "geofence_exit_parked"
    GEOFENCE_EXIT_RIDE = "geofence_exit_ride"
    SIREN_TAMPER = "siren_tamper"


class SirenHealth(StrEnum):
    OK = "ok"
    FAULTY = "faulty"
    TAMPERED = "tampered"
    UNKNOWN = "unknown"


class AlertBody(BaseModel):
    """ALERT: the bike decided something is wrong. Resent with the same seq until ALERT_ACK arrives."""

    alert_type: AlertType
    detected_at: int  # ms, bike clock
    decided_on: str  # "edge" or "cloud"
    rule: str | None = None
    lat: float | None = None
    lon: float | None = None
    distance_m: float | None = None
    siren_on: bool = False
    ride_id: int | None = None


class AlertUpdateBody(BaseModel):
    """ALERT_UPDATE: a tracking-mode position and siren state for an open alert. Not resent."""

    alert_seq: int
    t: int  # ms
    lat: float
    lon: float
    speed_mps: float | None = None
    siren_on: bool


class AlertAckBody(BaseModel):
    alert_seq: int
    alert_id: int


class HealthBody(BaseModel):
    """Theft-detection fields a bike adds to its STATE and HEARTBEAT. Missing on bikes without the feature."""

    siren_health: SirenHealth
    battery_pct: int
    frozen: bool = False


class MotionTelemetryBody(BaseModel):
    """Cloud detection: the bike's sensor samples, batched. Each sample is [t, lat, lon, speed_mps, accel_std];
    t is seconds on the bike's sensor clock, and any value but t may be null."""

    rule: str
    samples: list[list[float | None]]
