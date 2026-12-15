from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select

from app.auth import CurrentUser, Session
from app.models import OPEN_RIDE_STATUSES, Ride
from app.park import request_park
from app.schemas import ParkIn, RideOut, UnlockIn
from app.unlock import request_unlock

router = APIRouter(prefix="/rides")


@router.post("/unlock", status_code=status.HTTP_201_CREATED)
async def unlock(body: UnlockIn, user: CurrentUser, session: Session) -> RideOut:
    return RideOut.model_validate(await request_unlock(session, user, body.bike_qr))


@router.post("/{ride_id}/park", status_code=status.HTTP_202_ACCEPTED)
async def park(ride_id: int, body: ParkIn, user: CurrentUser, session: Session) -> RideOut:
    return RideOut.model_validate(await request_park(session, user, ride_id, body.spot_qr))


@router.get("/current")
async def current_ride(user: CurrentUser, session: Session) -> RideOut | None:
    ride = await session.scalar(
        select(Ride).where(Ride.user_id == user.id, Ride.status.in_(OPEN_RIDE_STATUSES))
    )
    return RideOut.model_validate(ride) if ride else None


@router.get("/{ride_id}")
async def get_ride(ride_id: int, user: CurrentUser, session: Session) -> RideOut:
    """One of the rider's own rides, open or ended (the app reads why a ride ended)."""
    ride = await session.get(Ride, ride_id)
    if ride is None or ride.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "ride_not_found")
    return RideOut.model_validate(ride)
