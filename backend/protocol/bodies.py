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
