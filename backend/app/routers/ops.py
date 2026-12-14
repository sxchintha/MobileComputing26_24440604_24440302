"""The operator dashboard: one static Leaflet page, and the JSON it refreshes from."""

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse
from sqlalchemy import select

from app.auth import CurrentOperator, Session
from app.models import OPEN_ALERT_STATUSES, Alert, Bike, Geofence
from app.routers.alerts import alert_out

router = APIRouter(prefix="/ops")
PAGE = Path(__file__).resolve().parents[1] / "static" / "ops.html"


@router.get("", include_in_schema=False)
async def page() -> FileResponse:
    """The page holds no data: it signs in and then calls /ops/state with an operator token."""
    return FileResponse(PAGE, media_type="text/html")


@router.get("/state")
async def state(session: Session, operator: CurrentOperator) -> dict:
    fence = await session.scalar(select(Geofence).where(Geofence.active))
    bikes = (await session.scalars(select(Bike).order_by(Bike.lock_id))).all()
    rows = await session.execute(
        select(Alert, Bike.lock_id).join(Bike, Bike.id == Alert.bike_id)
        .where(Alert.status.in_(OPEN_ALERT_STATUSES)).order_by(Alert.received_at.desc())
    )
    return {
        "geofence": {"version": fence.version, "polygon": fence.polygon, "margin_m": fence.margin_m} if fence else None,
        "bikes": [
            {"bike": b.lock_id, "status": b.status, "lock_state": b.lock_state, "lat": b.last_lat, "lon": b.last_lon,
             "detection_mode": b.detection_mode, "detection_rule": b.detection_rule, "siren_health": b.siren_health,
             "battery_pct": b.battery_pct, "last_heartbeat_at": b.last_heartbeat_at, "delivery_mode": b.delivery_mode}
            for b in bikes
        ],
        "alerts": [alert_out(a, code) for a, code in rows.all()],
    }
