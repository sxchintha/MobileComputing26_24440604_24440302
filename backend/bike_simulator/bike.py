"""One bike's controller: what each command does, and what the bike remembers across restarts."""

import asyncio
import logging
import os
import time
import uuid
from collections import deque
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel, ValidationError

from bike_simulator.siren import Siren
from protocol.bodies import (
    AckBody,
    AckStatus,
    AlertAckBody,
    AlertBody,
    AlertUpdateBody,
    HealthBody,
    LockState,
    OfflineBody,
    StateBody,
)
from protocol.envelope import Envelope, MessageType, decode, encode, sign, verify

logger = logging.getLogger(__name__)

# Far more than can arrive within one command's lifetime; anything older is rejected as expired anyway.
SEEN_LIMIT = 500
LOCK_COMMANDS = {MessageType.UNLOCK: LockState.UNLOCKED, MessageType.LOCK: LockState.LOCKED}
THEFT_COMMANDS = {MessageType.SIREN_ON, MessageType.SIREN_OFF, MessageType.RELEASE, MessageType.LOCK_WHEN_STOPPED}
# Tracking-mode positions kept while offline; older ones are dropped first.
UPDATE_LIMIT = 200


def now_ms() -> int:
    return time.time_ns() // 1_000_000


class SavedState(BaseModel):
    seq: int
    lock_state: LockState = LockState.LOCKED
    last_cmd_msg_id: uuid.UUID | None = None
    seen: dict[uuid.UUID, int] = {}  # command msg_id -> when the bike first handled it
    # Theft detection. Saved so a reboot keeps the bike frozen and keeps resending unacknowledged alerts.
    frozen: bool = False
    open_alert_seq: int | None = None
    open_alert_id: int | None = None  # the backend's id for it, learned from ALERT_ACK; RELEASE must name it
    ride_id: int | None = None  # from the UNLOCK that started the current ride
    pending_alerts: dict[int, str] = {}  # seq -> encoded ALERT, until the backend acknowledges it


class Bike:
    def __init__(self, bike_id: str, key: str | None, state_file: Path) -> None:
        """A key of None switches signing off."""
        self.id = bike_id
        self.key = key
        self.state_file = state_file
        self.session_id = ""
        # Theft detection: off unless a TheftUnit is attached. The siren is part of the bike.
        self.siren = Siren()
        self.theft_enabled = False
        self.updates: deque[Envelope] = deque(maxlen=UPDATE_LIMIT)
        self.outbox_changed = asyncio.Event()
        # Called after an operator's RELEASE, so detection watches the bike again from where it is.
        self.on_release: Callable[[], None] | None = None
        # Called when the backend's SIREN_ON reports a theft it decided (cloud mode).
        self.on_cloud_theft: Callable[[int], None] | None = None
        # Called when the lock opens (a ride starts) or closes; and on the backend's LOCK_WHEN_STOPPED.
        self.on_lock_change: Callable[[LockState], None] | None = None
        self.on_lock_when_stopped: Callable[[], bool] | None = None
        # Payload bytes sent, by message type: Experiment 2's telemetry cost.
        self.sent_bytes: dict[str, int] = {}
        if state_file.exists():
            self.state = SavedState.model_validate_json(state_file.read_bytes())
        else:
            # Starting from the clock keeps seq increasing even if the state file is lost.
            self.state = SavedState(seq=now_ms())

    def new_session(self) -> Envelope:
        """Start a new connection and return its Last Will."""
        self.session_id = uuid.uuid4().hex
        return self._message(MessageType.OFFLINE, OfflineBody(session_id=self.session_id))

    def state_message(self, type: MessageType = MessageType.STATE) -> Envelope:
        body = StateBody(
            lock_state=self.state.lock_state,
            last_cmd_msg_id=self.state.last_cmd_msg_id,
            session_id=self.session_id,
        )
        if not self.theft_enabled:
            return self._message(type, body)
        health = HealthBody(siren_health=self.siren.health, battery_pct=round(self.siren.battery_pct), frozen=self.state.frozen)
        return self._message(type, _Merged(**body.model_dump(mode="json"), **health.model_dump(mode="json")))

    def heartbeat_message(self) -> Envelope:
        return self.state_message(MessageType.HEARTBEAT)

    # --- theft detection -------------------------------------------------------------------------

    def raise_alert(self, body: AlertBody, freeze: bool = True) -> Envelope:
        """Queue a signed ALERT, freezing the bike unless told not to (a ride warning). On disk before it is sent."""
        if freeze:
            self.state.frozen = True
        message = self._message(MessageType.ALERT, body, keep=lambda m: self._keep_alert(m))
        logger.warning("ALERT %s queued (seq %s)", body.alert_type, message.seq)
        self.outbox_changed.set()
        return message

    def _keep_alert(self, message: Envelope) -> None:
        assert message.seq is not None
        self.state.open_alert_seq = message.seq
        self.state.pending_alerts = {**self.state.pending_alerts, message.seq: encode(message).decode()}

    def lock_now(self) -> None:
        """Escalated ride, bike stopped: close the lock and freeze. The STATE tells the backend to end the ride."""
        self.state.lock_state = LockState.LOCKED
        self.state.frozen = True
        self.updates.append(self.state_message())
        self.outbox_changed.set()
        logger.warning("LOCKED at stop (ride %s ended by the system)", self.state.ride_id)

    def track(self, body: AlertUpdateBody) -> None:
        self.updates.append(self._message(MessageType.ALERT_UPDATE, body))
        self.outbox_changed.set()

    def count_sent(self, message: Envelope, size: int) -> None:
        self.sent_bytes[message.type.value] = self.sent_bytes.get(message.type.value, 0) + size

    def send_telemetry(self, body: BaseModel) -> None:
        """Cloud mode: queue a batch of sensor samples. Kept with tracking positions while offline."""
        self.updates.append(self._message(MessageType.MOTION_TELEMETRY, body))
        self.outbox_changed.set()

    def pending_alert_messages(self) -> list[Envelope]:
        return [decode(raw.encode()) for _, raw in sorted(self.state.pending_alerts.items())]

    def take_updates(self) -> list[Envelope]:
        out = list(self.updates)
        self.updates.clear()
        return out

    def _alert_acked(self, command: Envelope) -> None:
        if self.key is not None and not verify(command, self.key):
            logger.warning("ALERT_ACK with a bad signature ignored")
            return
        try:
            ack = AlertAckBody.model_validate(command.body)
        except ValidationError:
            logger.warning("malformed ALERT_ACK ignored")
            return
        if ack.alert_seq == self.state.open_alert_seq and self.state.open_alert_id != ack.alert_id:
            self.state.open_alert_id = ack.alert_id
            self._save()
        if self.state.pending_alerts.pop(ack.alert_seq, None) is not None:
            self.state.pending_alerts = dict(self.state.pending_alerts)
            self._save()
            logger.info("ALERT seq %s acknowledged as alert %s", ack.alert_seq, ack.alert_id)

    def handle_command(self, payload: bytes) -> list[Envelope]:
        """Act on a received command and return the replies to publish, in order."""
        try:
            command = decode(payload)
        except ValidationError:
            logger.warning("malformed command")
            return []
        if command.bike_id != self.id or command.dir != "down":
            return []
        if command.type == MessageType.ALERT_ACK:
            self._alert_acked(command)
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
            elif command.type == MessageType.UNLOCK and self.state.frozen:
                # A theft alert is open: only an operator's RELEASE opens the lock.
                status = AckStatus.REJECTED_FROZEN
            elif command.type in THEFT_COMMANDS:
                status = self._theft_command(command)
                changed = command.type == MessageType.RELEASE and status == AckStatus.OK
            elif command.type in LOCK_COMMANDS:
                # The lock motor is mocked, so it moves instantly.
                target = LOCK_COMMANDS[command.type]
                changed = self.state.lock_state != target
                self.state.lock_state = target
                self.state.last_cmd_msg_id = command.msg_id
                ride_id = command.body.get("ride_id")
                self.state.ride_id = ride_id if target == LockState.UNLOCKED and isinstance(ride_id, int) else None
                status = AckStatus.OK
                if changed and self.on_lock_change is not None:
                    self.on_lock_change(target)
            else:
                status = AckStatus.REJECTED

        logger.info("%s %s: %s, lock %s", command.type, command.msg_id, status, self.state.lock_state)
        ack = AckBody(cmd_msg_id=command.msg_id, status=status, lock_ts=acted_at, state=self.state.lock_state)
        replies = [self._message(MessageType.ACK, ack)]
        if changed:
            replies.append(self.state_message())
        return replies

    def _theft_command(self, command: Envelope) -> AckStatus:
        """SIREN_ON / SIREN_OFF / RELEASE. Already checked: signature, duplicate, expiry."""
        now = time.monotonic()
        if command.type == MessageType.LOCK_WHEN_STOPPED:
            # Close the lock at the next stop; never while moving. Only meaningful during a ride.
            if self.state.lock_state != LockState.UNLOCKED or self.on_lock_when_stopped is None:
                return AckStatus.REJECTED
            return AckStatus.OK if self.on_lock_when_stopped() else AckStatus.REJECTED
        if command.type == MessageType.SIREN_OFF:
            self.siren.stop(now, "operator")
            return AckStatus.OK
        if command.type == MessageType.SIREN_ON:
            # Cloud detection decided theft: freeze, so only the operator's RELEASE for this alert opens the lock.
            alert_id = command.body.get("alert_id")
            if isinstance(alert_id, int) and not self.state.frozen:
                self.state.frozen = True
                self.state.open_alert_id = alert_id
                if self.on_cloud_theft is not None:
                    self.on_cloud_theft(alert_id)
            # The bike's own limits still apply: a signed command can't keep the siren on.
            return AckStatus.OK if self.siren.start(now, "backend") else AckStatus.REJECTED
        # RELEASE: only for the alert the bike has open, so an old or misdirected RELEASE does nothing.
        alert_id = command.body.get("alert_id")
        if not self.state.frozen or alert_id is None or alert_id != self.state.open_alert_id:
            logger.warning("RELEASE for alert %s refused (open alert %s)", alert_id, self.state.open_alert_id)
            return AckStatus.REJECTED
        self.siren.stop(now, "released")
        self.state.frozen = False
        self.state.open_alert_seq = None
        self.state.open_alert_id = None
        self.state.pending_alerts = {}
        logger.warning("RELEASED by operator (alert %s); watching again", alert_id)
        if self.on_release is not None:
            self.on_release()
        return AckStatus.OK

    def _message(self, type: MessageType, body: BaseModel, keep=None) -> Envelope:
        """Build the next message. The state is on disk before the message can be sent.

        `keep` records the signed message in the state before that save, for messages resent until acknowledged.
        """
        self.state.seq += 1
        message = Envelope(
            msg_id=uuid.uuid4(),
            bike_id=self.id,
            dir="up",
            type=type,
            issued_at=now_ms(),
            seq=self.state.seq,
            body=body.model_dump(mode="json"),
        )
        message = message if self.key is None else sign(message, self.key)
        if keep is not None:
            keep(message)
        self._save()
        return message

    def _save(self) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.state_file.with_suffix(".tmp")
        with temporary.open("w") as file:
            file.write(self.state.model_dump_json())
            file.flush()
            os.fsync(file.fileno())
        # Replacing in one step means a crash leaves either the old state or the new one.
        temporary.replace(self.state_file)


class _Merged(BaseModel):
    """A body made of several bodies' fields."""

    model_config = {"extra": "allow"}
