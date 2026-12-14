"""Stage 3 of theft detection: schema, seed data, service area API and the operator role."""

import jwt
import pytest
from fastapi import HTTPException
from sqlalchemy import select, update

from app.auth import ALGORITHM, require_operator
from app.config import settings
from app.db import SessionLocal
from app.models import Bike, Geofence, Spot, User
from app.seed import GEOFENCE_MARGIN_M, OPERATOR_EMAIL, OPERATOR_PASSWORD
from tests.conftest import auth_headers
from tests.test_unlock import RICH, unlock
from theft_detection.geo import signed_boundary_distance_m


async def login(client, email: str, password: str) -> str:
    resp = await client.post("/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()["token"]


async def test_active_geofence(client):
    resp = await client.get("/geofences/active")
    assert resp.status_code == 200
    body = resp.json()
    assert body["version"] == 1
    assert body["margin_m"] == GEOFENCE_MARGIN_M
    assert len(body["polygon"]) == 5
    assert all(len(corner) == 2 for corner in body["polygon"])


async def test_geofence_needs_no_login(client):
    assert (await client.get("/geofences/active")).status_code == 200


async def test_every_spot_is_well_inside_the_service_area(client):
    polygon = [tuple(c) for c in (await client.get("/geofences/active")).json()["polygon"]]
    async with SessionLocal() as session:
        spots = (await session.scalars(select(Spot))).all()
    assert spots
    for spot in spots:
        # Negative = inside. At least 100 m in, so drift near a spot can't reach the boundary margin.
        assert signed_boundary_distance_m((spot.lat, spot.lon), polygon) < -100, spot.name


async def test_no_active_geofence_is_404(client):
    async with SessionLocal() as session:
        await session.execute(update(Geofence).values(active=False))
        await session.commit()
    resp = await client.get("/geofences/active")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "no_active_geofence"


async def test_only_one_geofence_can_be_active(client):
    async with SessionLocal() as session:
        session.add(Geofence(version=2, name="second", polygon=[[0, 0], [0, 1], [1, 1]], margin_m=15, active=True))
        with pytest.raises(Exception, match="uq_geofences_one_active"):
            await session.commit()


@pytest.mark.parametrize(("email", "password", "role"), [(RICH, "rider-pass", "rider"), (OPERATOR_EMAIL, OPERATOR_PASSWORD, "operator")])
async def test_token_carries_role(client, email, password, role):
    token = await login(client, email, password)
    assert jwt.decode(token, settings.jwt_secret, algorithms=[ALGORITHM])["role"] == role
    me = await client.get("/me", headers={"Authorization": f"Bearer {token}"})
    assert me.json()["role"] == role


async def test_require_operator():
    async with SessionLocal() as session:
        rider = await session.scalar(select(User).where(User.email == RICH))
        operator = await session.scalar(select(User).where(User.email == OPERATOR_EMAIL))
    assert await require_operator(operator) is operator
    with pytest.raises(HTTPException) as refused:
        await require_operator(rider)
    assert refused.value.status_code == 403
    assert refused.value.detail == "operator_only"


async def test_frozen_bike_cannot_be_rented(client):
    async with SessionLocal() as session:
        await session.execute(update(Bike).where(Bike.lock_id == "B001").values(status="frozen"))
        await session.commit()
    resp = await unlock(client, await auth_headers(client, RICH))
    assert resp.status_code == 409
    assert resp.json()["detail"] == "bike_unavailable"


async def test_new_bike_columns_have_defaults():
    async with SessionLocal() as session:
        bike = await session.scalar(select(Bike).where(Bike.lock_id == "B001"))
    assert (bike.detection_mode, bike.detection_rule, bike.siren_health) == ("edge", "fusion", "unknown")
    assert bike.battery_pct is None and bike.last_heartbeat_at is None
