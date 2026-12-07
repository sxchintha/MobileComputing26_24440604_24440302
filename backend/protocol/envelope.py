"""The signed message envelope shared by the backend and the bike simulator."""

import hashlib
import hmac
import json
import uuid
from enum import StrEnum
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, JsonValue, model_validator


class MessageType(StrEnum):
    # Down: backend to bike
    UNLOCK = "UNLOCK"
    LOCK = "LOCK"
    SIREN_ON = "SIREN_ON"
    SIREN_OFF = "SIREN_OFF"
    LOCK_WHEN_STOPPED = "LOCK_WHEN_STOPPED"
    RELEASE = "RELEASE"
    ALERT_ACK = "ALERT_ACK"
    CONFIG_UPDATE = "CONFIG_UPDATE"
    # Up: bike to backend
    ACK = "ACK"
    STATE = "STATE"
    HEARTBEAT = "HEARTBEAT"
    OFFLINE = "OFFLINE"
    ALERT = "ALERT"
    ALERT_UPDATE = "ALERT_UPDATE"
    RIDE_TELEMETRY = "RIDE_TELEMETRY"
    MOTION_TELEMETRY = "MOTION_TELEMETRY"


DOWN_TYPES = frozenset(
    {
        MessageType.UNLOCK,
        MessageType.LOCK,
        MessageType.SIREN_ON,
        MessageType.SIREN_OFF,
        MessageType.LOCK_WHEN_STOPPED,
        MessageType.RELEASE,
        MessageType.ALERT_ACK,
        MessageType.CONFIG_UPDATE,
    }
)

# Omitted from the wire and from the signature when unset. Nulls inside `body` are kept.
OPTIONAL_FIELDS = ("expires_at", "seq", "sig")


class Envelope(BaseModel):
    # Strict: a coerced value (such as a string timestamp) would not match what the sender signed.
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    v: Literal[1] = 1
    msg_id: uuid.UUID
    bike_id: str
    dir: Literal["down", "up"]
    type: MessageType
    issued_at: int
    expires_at: int | None = None
    seq: int | None = None
    body: dict[str, JsonValue]
    sig: str | None = None

    @model_validator(mode="after")
    def check_direction(self) -> Self:
        if (self.type in DOWN_TYPES) != (self.dir == "down"):
            raise ValueError(f"{self.type} cannot be sent {self.dir}")
        if self.dir == "up":
            if self.seq is None or self.expires_at is not None:
                raise ValueError("up messages carry seq and no expires_at")
        elif self.seq is not None or (self.expires_at is None) != (self.type == MessageType.CONFIG_UPDATE):
            raise ValueError("down messages carry no seq, and expires_at unless CONFIG_UPDATE")
        return self


def _fields(message: Envelope) -> dict[str, object]:
    unset = {name for name in OPTIONAL_FIELDS if getattr(message, name) is None}
    return message.model_dump(mode="json", exclude=unset)


def _canonical(fields: dict[str, object]) -> bytes:
    return json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def _signature(message: Envelope, key: str) -> str:
    fields = _fields(message)
    fields.pop("sig", None)
    return hmac.new(key.encode(), _canonical(fields), hashlib.sha256).hexdigest()


def sign(message: Envelope, key: str) -> Envelope:
    return message.model_copy(update={"sig": _signature(message, key)})


def verify(message: Envelope, key: str) -> bool:
    if message.sig is None:
        return False
    try:
        expected = _signature(message, key)
    except ValueError:  # NaN or unpaired surrogates cannot be canonicalized
        return False
    return hmac.compare_digest(expected.encode(), message.sig.encode(errors="replace"))


def encode(message: Envelope) -> bytes:
    return _canonical(_fields(message))


def decode(payload: bytes) -> Envelope:
    """Parse a received payload. Raises pydantic.ValidationError; does not check the signature."""
    return Envelope.model_validate_json(payload)


def derive_bike_key(master_key: str, bike_id: str) -> str:
    return hmac.new(master_key.encode(), bike_id.encode(), hashlib.sha256).hexdigest()


def derive_bike_token(bike_key: str) -> str:
    """The bike's HTTP credential. Derived one way, so sending it does not reveal the signing key."""
    return hmac.new(bike_key.encode(), b"http-token", hashlib.sha256).hexdigest()


def derive_bike_mqtt_password(bike_key: str) -> str:
    """The bike's broker password. Derived one way, like the HTTP token, so sending it does not reveal the signing key."""
    return hmac.new(bike_key.encode(), b"mqtt-password", hashlib.sha256).hexdigest()


def derive_backend_mqtt_password(master_key: str) -> str:
    return hmac.new(master_key.encode(), b"mqtt-backend", hashlib.sha256).hexdigest()
