"""Theft alerts from bikes, and the alerts the backend raises itself (contact lost).

Like reconcile.py, every change locks the bike row first, so changes to one bike happen one at a time.
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.commands import add_command, from_ms, new_command, to_ms
from app.config import settings
from app.db import SessionLocal
from app.models import OPEN_ALERT_STATUSES, Alert, AlertPosition, AuditLog, Bike, Command, Ride
from app.park import charge, release_spots
from app.reconcile import lock_bike_row
from protocol.bodies import AckStatus, AlertAckBody, AlertBody, AlertType, AlertUpdateBody, HealthBody, LockState
from protocol.envelope import Envelope, MessageType, derive_bike_key, sign

logger = logging.getLogger(__name__)

# Alerts that mean a parked bike is being stolen: the bike is frozen and can't be rented.
FREEZING = {AlertType.MOTION_THEFT, AlertType.GEOFENCE_EXIT_PARKED}
# A parked bike that has sent no heartbeat for this long raises contact_lost.
CONTACT_LOST_SECONDS = 120
ALERT_ACK_TTL_SECONDS = 30


async def record_alert(session: AsyncSession, bike_code: str, seq: int, body: AlertBody, now: datetime) -> int | None:
    """Store an ALERT once, however often the bike resends it. Returns the alert's id."""
    bike = await lock_bike_row(session, bike_code)
    if bike is None:
        return None
    alert_id = await session.scalar(
        insert(Alert)
        .values(
            bike_id=bike.id, seq=seq, type=body.alert_type.value, status="open", decided_on=body.decided_on,
            rule=body.rule, ride_id=body.ride_id, detected_at=from_ms(body.detected_at), received_at=now,
            lat=body.lat, lon=body.lon, distance_m=body.distance_m, siren_on=body.siren_on,
        )
        .on_conflict_do_nothing(index_elements=[Alert.bike_id, Alert.seq])
        .returning(Alert.id)
    )
    if alert_id is None:  # a resend: already stored
        alert_id = await session.scalar(select(Alert.id).where(Alert.bike_id == bike.id, Alert.seq == seq))
        await session.commit()
        return alert_id
    if body.alert_type in FREEZING and bike.status != "in_ride":
        bike.status = "frozen"
        await release_spots(session, bike.id)  # the bike has left its spot
    if body.lat is not None and body.lon is not None:
        session.add(AlertPosition(alert_id=alert_id, t=from_ms(body.detected_at), lat=body.lat, lon=body.lon))
        bike.last_lat, bike.last_lon, bike.last_fix_at = body.lat, body.lon, from_ms(body.detected_at)
    await session.commit()
    logger.warning("alert %s: %s on bike %s (%s, %s)", alert_id, body.alert_type, bike_code, body.decided_on, body.rule)
    return alert_id


async def record_update(session: AsyncSession, bike_code: str, body: AlertUpdateBody) -> None:
    bike = await lock_bike_row(session, bike_code)
    if bike is None:
        return
    alert = await session.scalar(select(Alert).where(Alert.bike_id == bike.id, Alert.seq == body.alert_seq))
    if alert is None:
        # The update overtook its alert; the alert's own position still arrives with it.
        await session.commit()
        return
    session.add(AlertPosition(alert_id=alert.id, t=from_ms(body.t), lat=body.lat, lon=body.lon, speed_mps=body.speed_mps))
    escalated = body.siren_on and not alert.siren_on
    alert.siren_on = body.siren_on
    bike.last_lat, bike.last_lon, bike.last_fix_at = body.lat, body.lon, from_ms(body.t)
    if escalated and alert.type == AlertType.GEOFENCE_EXIT_RIDE and bike.status == "in_ride":
        # The ride escalated to the siren: the backend confirms "lock at the next stop" with a signed command.
        add_command(session, bike, alert.ride_id, MessageType.LOCK_WHEN_STOPPED, datetime.now(UTC), alert_id=alert.id)
    await session.commit()


def alert_ack(bike_code: str, seq: int, alert_id: int, now: datetime) -> Envelope:
    message = Envelope(
        msg_id=uuid.uuid4(),
        bike_id=bike_code,
        dir="down",
        type=MessageType.ALERT_ACK,
        issued_at=to_ms(now),
        expires_at=to_ms(now + timedelta(seconds=ALERT_ACK_TTL_SECONDS)),
        body=AlertAckBody(alert_seq=seq, alert_id=alert_id).model_dump(mode="json"),
    )
    if not settings.command_signing:
        return message
    return sign(message, derive_bike_key(settings.command_master_key, bike_code))


async def apply_health(session: AsyncSession, bike_code: str, health: HealthBody, now: datetime) -> None:
    """Siren health and battery from a STATE or HEARTBEAT. Hearing from the bike closes contact_lost."""
    bike = await lock_bike_row(session, bike_code)
    if bike is None:
        return
    bike.siren_health = health.siren_health.value
    bike.battery_pct = health.battery_pct
    bike.last_heartbeat_at = now
    lost = await session.scalars(
        select(Alert).where(Alert.bike_id == bike.id, Alert.type == "contact_lost", Alert.status.in_(OPEN_ALERT_STATUSES))
    )
    for alert in lost:
        alert.status, alert.closed_at = "resolved", now
        logger.info("bike %s is back in contact; alert %s closed", bike_code, alert.id)
    await session.commit()


async def raise_contact_lost(now: datetime) -> None:
    """A parked bike with theft detection that went quiet: it may have been taken somewhere with no signal."""
    deadline = now - timedelta(seconds=CONTACT_LOST_SECONDS)
    async with SessionLocal() as session:
        quiet = await session.scalars(
            select(Bike.lock_id).where(
                Bike.last_heartbeat_at < deadline, Bike.status.in_(("available", "frozen", "maintenance"))
            )
        )
    for bike_code in quiet.all():
        async with SessionLocal() as session:
            bike = await lock_bike_row(session, bike_code)
            if bike is None or bike.last_heartbeat_at is None or bike.last_heartbeat_at >= deadline:
                continue
            already = await session.scalar(
                select(Alert.id).where(
                    Alert.bike_id == bike.id, Alert.type == "contact_lost", Alert.status.in_(OPEN_ALERT_STATUSES)
                )
            )
            if already is None:
                session.add(Alert(bike_id=bike.id, type="contact_lost", status="open", decided_on="backend",
                                  detected_at=bike.last_heartbeat_at, received_at=now, lat=bike.last_lat, lon=bike.last_lon))
                logger.warning("contact lost with bike %s (no heartbeat since %s)", bike_code, bike.last_heartbeat_at)
            await session.commit()


async def has_open_freezing_alert(session: AsyncSession, bike_id: int) -> bool:
    return (
        await session.scalar(
            select(Alert.id).where(
                Alert.bike_id == bike_id,
                Alert.type.in_([t.value for t in FREEZING]),
                Alert.status.in_(OPEN_ALERT_STATUSES),
            )
        )
    ) is not None


# --- operator actions ---------------------------------------------------------------------------------

class AlertNotFound(Exception):
    pass


class AlertClosed(Exception):
    pass


# Action -> the alert's new status.
ACTION_STATUS = {"silence": "silenced", "resolve": "resolved", "false_alarm": "false_alarm", "release": "resolved"}


async def operator_action(
    session: AsyncSession, alert_id: int, action: str, operator_id: int, reason: str | None, now: datetime
) -> Alert:
    """Apply an operator's decision and queue the signed commands that carry it to the bike.

    - silence: SIREN_OFF. The bike stays frozen and keeps tracking.
    - resolve / false_alarm: the alert is closed and the bike gets RELEASE (unfreeze, siren off). It becomes
      available again when the bike acknowledges the RELEASE.
    - release: as resolve, then UNLOCK, so a recovery team can take the bike. The bike goes to maintenance.
    Every action is written to the audit log.
    """
    alert = await session.get(Alert, alert_id)
    if alert is None:
        raise AlertNotFound
    bike = await session.scalar(select(Bike).where(Bike.id == alert.bike_id).with_for_update())
    assert bike is not None
    await session.refresh(alert, with_for_update=True)
    if alert.status not in OPEN_ALERT_STATUSES or (action == "silence" and alert.status != "open"):
        raise AlertClosed

    alert.status = ACTION_STATUS[action]
    freezing = alert.type in {t.value for t in FREEZING} or bike.status == "frozen"
    if action == "silence":
        add_command(session, bike, alert.ride_id, MessageType.SIREN_OFF, now, alert_id=alert.id)
    else:
        alert.closed_at, alert.closed_by = now, operator_id
        if freezing or alert.siren_on:
            add_command(session, bike, alert.ride_id, MessageType.RELEASE, now, alert_id=alert.id)
        if action == "release":
            bike.status = "maintenance"
            # Sent after the RELEASE: a frozen bike refuses UNLOCK. It names the alert so it can be resent.
            add_command(session, bike, None, MessageType.UNLOCK, now + timedelta(milliseconds=1), alert_id=alert.id)
    session.add(AuditLog(user_id=operator_id, action=action, alert_id=alert.id, bike_id=bike.id, reason=reason))
    await session.commit()
    logger.warning("operator %s: %s alert %s on bike %s", operator_id, action, alert.id, bike.lock_id)
    return alert


def _still_needed(command: Command, alert: Alert, bike: Bike) -> bool:
    """Whether an operator's command that never reached the bike should be sent again."""
    if command.type == MessageType.SIREN_OFF:
        return alert.status == "silenced" and alert.siren_on
    if command.type == MessageType.RELEASE:
        return alert.status not in OPEN_ALERT_STATUSES and bike.status in ("frozen", "maintenance")
    # The recovery team's UNLOCK after a release.
    return bike.status == "maintenance" and bike.lock_state != LockState.UNLOCKED


async def resend_operator_commands(now: datetime) -> None:
    """Resend an operator's SIREN_OFF, RELEASE or recovery UNLOCK that expired before the bike was reachable.

    Without this, a bike that was offline for longer than a command's lifetime when the operator acted would
    stay frozen (or sounding) for good, with its alert already closed. Like `resend_relocks`, a command is
    resent until the bike answers it; an `expired` answer counts as not delivered.
    """
    async with SessionLocal() as session:
        candidates = await session.execute(
            select(Bike.lock_id, Command.alert_id, Command.type)
            .join(Bike, Bike.id == Command.bike_id)
            .where(
                Command.alert_id.is_not(None),
                Command.type.in_((MessageType.SIREN_OFF, MessageType.RELEASE, MessageType.UNLOCK)),
                Command.expires_at <= now,
                or_(Command.acked_at.is_(None), Command.ack_status == AckStatus.EXPIRED),
            )
            .distinct()
        )
    # RELEASE before UNLOCK: a frozen bike refuses UNLOCK.
    order = {MessageType.SIREN_OFF: 0, MessageType.RELEASE: 1, MessageType.UNLOCK: 2}
    for bike_code, alert_id, kind in sorted(candidates.all(), key=lambda row: order[row[2]]):
        async with SessionLocal() as session:
            bike = await lock_bike_row(session, bike_code)
            alert = await session.get(Alert, alert_id)
            if bike is None or alert is None:
                continue
            latest = await session.scalar(
                select(Command)
                .where(Command.bike_id == bike.id, Command.alert_id == alert_id, Command.type == kind)
                .order_by(Command.issued_at.desc())
                .limit(1)
            )
            undelivered = latest.acked_at is None or latest.ack_status == AckStatus.EXPIRED
            if latest.expires_at <= now and undelivered and _still_needed(latest, alert, bike):
                add_command(session, bike, latest.ride_id, kind, now + timedelta(milliseconds=order[kind]),
                            alert_id=alert_id)
                logger.warning("resending %s for alert %s to bike %s: the last one was not delivered",
                               kind, alert_id, bike_code)
                await session.commit()
                new_command.set()


async def end_ride_on_theft(session: AsyncSession, bike: Bike, locked_at: datetime) -> bool:
    """The bike closed its lock at a stop after leaving the service area: end the ride for the system.

    Called with the bike row held, when a bike in a ride reports its lock closed. Returns False if no ride
    escalation is open for it (a normal park is handled by the unlock feature).
    """
    alert = await session.scalar(
        select(Alert).where(Alert.bike_id == bike.id, Alert.type == AlertType.GEOFENCE_EXIT_RIDE.value,
                            Alert.status.in_(OPEN_ALERT_STATUSES)).order_by(Alert.id.desc())
    )
    if alert is None or alert.ride_id is None:
        return False
    ride = await session.get(Ride, alert.ride_id)
    if ride is None or ride.status != "active":
        return False
    ride.status, ride.ended_at = "ended", locked_at
    ride.end_reason, ride.flagged_for_review = "system_theft", True
    await charge(session, ride, locked_at)  # the fare so far; any penalty is the operator's decision
    bike.status = "frozen"
    logger.warning("ride %s ended by the system: bike %s locked outside the service area", ride.id, bike.lock_id)
    return True
