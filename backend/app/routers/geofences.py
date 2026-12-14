from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select

from app.auth import Session
from app.models import Geofence
from app.schemas import GeofenceOut

router = APIRouter()


@router.get("/geofences/active")
async def active_geofence(session: Session) -> GeofenceOut:
    """The service area. Public: bikes and the rider app fetch it and cache it by version."""
    fence = await session.scalar(select(Geofence).where(Geofence.active))
    if fence is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no_active_geofence")
    return GeofenceOut(version=fence.version, name=fence.name, polygon=fence.polygon, margin_m=fence.margin_m)
