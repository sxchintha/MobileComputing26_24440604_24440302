"""Theft alerts for operators: list them, and act on them. Operator role only."""

from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select

from app.alerts import AlertClosed, AlertNotFound, operator_action
from app.auth import CurrentOperator, Session
from app.commands import new_command
from app.models import OPEN_ALERT_STATUSES, Alert, AlertPosition, AuditLog, Bike, User
from app.schemas import AlertActionIn, AlertOut

router = APIRouter(prefix="/alerts")


def alert_out(alert: Alert, bike_code: str) -> AlertOut:
    return AlertOut.model_validate({**{c: getattr(alert, c) for c in AlertOut.model_fields if c != "bike"},
                                    "bike": bike_code})


@router.get("")
async def list_alerts(
    session: Session, operator: CurrentOperator, state: Literal["open", "all"] = "open"
) -> list[AlertOut]:
    query = select(Alert, Bike.lock_id).join(Bike, Bike.id == Alert.bike_id).order_by(Alert.received_at.desc())
    if state == "open":
        query = query.where(Alert.status.in_(OPEN_ALERT_STATUSES))
    rows = await session.execute(query.limit(200))
    return [alert_out(alert, code) for alert, code in rows.all()]


@router.get("/{alert_id}")
async def alert_detail(alert_id: int, session: Session, operator: CurrentOperator) -> dict:
    """One alert with its tracking trail and its audit timeline."""
    row = (await session.execute(select(Alert, Bike.lock_id).join(Bike, Bike.id == Alert.bike_id)
                                 .where(Alert.id == alert_id))).first()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "alert_not_found")
    alert, code = row
    trail = (await session.scalars(select(AlertPosition).where(AlertPosition.alert_id == alert_id)
                                   .order_by(AlertPosition.t))).all()
    audit = (await session.execute(select(AuditLog, User.email).join(User, User.id == AuditLog.user_id)
                                   .where(AuditLog.alert_id == alert_id).order_by(AuditLog.id))).all()
    return {
        "alert": alert_out(alert, code),
        "trail": [{"t": p.t, "lat": p.lat, "lon": p.lon, "speed_mps": p.speed_mps} for p in trail],
        "audit": [{"at": a.created_at, "action": a.action, "by": email, "reason": a.reason} for a, email in audit],
    }


async def act(session: Session, operator: CurrentOperator, alert_id: int, action: str, reason: str | None) -> AlertOut:
    try:
        alert = await operator_action(session, alert_id, action, operator.id, reason, datetime.now(UTC))
    except AlertNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "alert_not_found") from None
    except AlertClosed:
        raise HTTPException(status.HTTP_409_CONFLICT, "alert_not_open") from None
    new_command.set()
    bike_code = await session.scalar(select(Bike.lock_id).where(Bike.id == alert.bike_id))
    return alert_out(alert, bike_code or "")


@router.post("/{alert_id}/silence")
async def silence(alert_id: int, session: Session, operator: CurrentOperator, body: AlertActionIn | None = None) -> AlertOut:
    """Siren off. The bike stays frozen and keeps sending its position."""
    return await act(session, operator, alert_id, "silence", body.reason if body else None)


@router.post("/{alert_id}/resolve")
async def resolve(alert_id: int, session: Session, operator: CurrentOperator, body: AlertActionIn | None = None) -> AlertOut:
    """Close the alert; the bike unfreezes and can be rented again."""
    return await act(session, operator, alert_id, "resolve", body.reason if body else None)


@router.post("/{alert_id}/false-alarm")
async def false_alarm(alert_id: int, session: Session, operator: CurrentOperator, body: AlertActionIn | None = None) -> AlertOut:
    """As resolve, and counted as a false alarm in Experiment 2."""
    return await act(session, operator, alert_id, "false_alarm", body.reason if body else None)


@router.post("/{alert_id}/release")
async def release(alert_id: int, body: AlertActionIn, session: Session, operator: CurrentOperator) -> AlertOut:
    """Unfreeze and open the lock for a recovery team. A reason is required; the bike goes to maintenance."""
    if not body.reason or not body.reason.strip():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "reason_required")
    return await act(session, operator, alert_id, "release", body.reason.strip())
