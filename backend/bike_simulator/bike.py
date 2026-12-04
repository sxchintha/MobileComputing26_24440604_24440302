"""One bike's controller: what each command does, and what the bike remembers across restarts."""

import logging
import os
import time
import uuid
from pathlib import Path

from pydantic import BaseModel, ValidationError

from protocol.bodies import AckBody, AckStatus, LockState, OfflineBody, StateBody
from protocol.envelope import Envelope, MessageType, decode, sign, verify

logger = logging.getLogger(__name__)

# Far more than can arrive within one command's lifetime; anything older is rejected as expired anyway.
SEEN_LIMIT = 500
LOCK_COMMANDS = {MessageType.UNLOCK: LockState.UNLOCKED, MessageType.LOCK: LockState.LOCKED}


def now_ms() -> int:
    return time.time_ns() // 1_000_000


class SavedState(BaseModel):
    seq: int
    lock_state: LockState = LockState.LOCKED
    last_cmd_msg_id: uuid.UUID | None = None
    seen: dict[uuid.UUID, int] = {}  # command msg_id -> when the bike first handled it


class Bike:
    def __init__(self, bike_id: str, key: str | None, state_file: Path) -> None:
        """A key of None switches signing off."""
        self.id = bike_id
        self.key = key
        self.state_file = state_file
        self.session_id = ""
        if state_file.exists():
            self.state = SavedState.model_validate_json(state_file.read_bytes())
        else:
            # Starting from the clock keeps seq increasing even if the state file is lost.
            self.state = SavedState(seq=now_ms())

    def new_session(self) -> Envelope:
        """Start a new connection and return its Last Will."""
        self.session_id = uuid.uuid4().hex
        return self._message(MessageType.OFFLINE, OfflineBody(session_id=self.session_id))

    def state_message(self) -> Envelope:
        body = StateBody(
            lock_state=self.state.lock_state,
            last_cmd_msg_id=self.state.last_cmd_msg_id,
            session_id=self.session_id,
        )
        return self._message(MessageType.STATE, body)

    def handle_command(self, payload: bytes) -> list[Envelope]:
        """Act on a received command and return the replies to publish, in order."""
        try:
            command = decode(payload)
        except ValidationError:
            logger.warning("malformed command")
            return []
        if command.bike_id != self.id or command.dir != "down" or command.type == MessageType.ALERT_ACK:
            return []

        now = now_ms()
        acted_at = now
        changed = False
        if self.key is not None and not verify(command, self.key):
            # Not remembered, so a forgery cannot use up the ID of a genuine command.
            status = AckStatus.BAD_SIG
        elif command.msg_id in self.state.seen:
            status = AckStatus.DUPLICATE
            acted_at = self.state.seen[command.msg_id]
        else:
            self.state.seen = dict([*self.state.seen.items(), (command.msg_id, now)][-SEEN_LIMIT:])
            if command.expires_at is not None and now > command.expires_at:
                status = AckStatus.EXPIRED
            elif command.type in LOCK_COMMANDS:
                # The lock motor is mocked, so it moves instantly.
                target = LOCK_COMMANDS[command.type]
                changed = self.state.lock_state != target
                self.state.lock_state = target
                self.state.last_cmd_msg_id = command.msg_id
                status = AckStatus.OK
            else:
                status = AckStatus.REJECTED

        logger.info("%s %s: %s, lock %s", command.type, command.msg_id, status, self.state.lock_state)
        ack = AckBody(cmd_msg_id=command.msg_id, status=status, lock_ts=acted_at, state=self.state.lock_state)
        replies = [self._message(MessageType.ACK, ack)]
        if changed:
            replies.append(self.state_message())
        return replies

    def _message(self, type: MessageType, body: BaseModel) -> Envelope:
        """Build the next message. The state is on disk before the message can be sent."""
        self.state.seq += 1
        self._save()
        message = Envelope(
            msg_id=uuid.uuid4(),
            bike_id=self.id,
            dir="up",
            type=type,
            issued_at=now_ms(),
            seq=self.state.seq,
            body=body.model_dump(mode="json"),
        )
        return message if self.key is None else sign(message, self.key)

    def _save(self) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.state_file.with_suffix(".tmp")
        with temporary.open("w") as file:
            file.write(self.state.model_dump_json())
            file.flush()
            os.fsync(file.fileno())
        # Replacing in one step means a crash leaves either the old state or the new one.
        temporary.replace(self.state_file)
