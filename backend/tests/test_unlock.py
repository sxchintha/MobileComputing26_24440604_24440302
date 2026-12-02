import asyncio
from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.models import Bike, Command, Plan, Ride, User, UserPackage
from tests.conftest import auth_headers

RICH = "rider1@example.com"
BROKE = "rider2@example.com"


async def unlock(client: AsyncClient, headers: dict[str, str], bike_qr: str = "BIKE-B001"):
    return await client.post("/rides/unlock", json={"bike_qr": bike_qr}, headers=headers)


async def test_health(client):
    assert (await client.get("/health")).json() == {"status": "ok"}


async def test_login_rejects_wrong_password(client):
    resp = await client.post("/auth/login", json={"email": RICH, "password": "wrong"})
    assert resp.status_code == 401


async def test_unlock_opens_ride_and_queues_command(client):
    resp = await unlock(client, await auth_headers(client, RICH))

    assert resp.status_code == 201
    ride = resp.json()
    assert ride["status"] == "pending_unlock"
    async with SessionLocal() as s:
        bike = await s.scalar(select(Bike).where(Bike.qr_code == "BIKE-B001"))
        cmd = await s.scalar(select(Command).where(Command.ride_id == ride["id"]))
    assert bike.status == "in_ride"
    assert (cmd.type, cmd.mode, cmd.bike_id) == ("UNLOCK", "mqtt", bike.id)
    assert cmd.expires_at - cmd.issued_at == timedelta(seconds=settings.command_ttl_seconds)


async def test_current_ride_returns_open_ride(client):
    headers = await auth_headers(client, RICH)
    assert (await client.get("/rides/current", headers=headers)).json() is None

    ride = (await unlock(client, headers)).json()
    assert (await client.get("/rides/current", headers=headers)).json()["id"] == ride["id"]


async def test_unlock_requires_balance_or_pass(client):
    headers = await auth_headers(client, BROKE)
    assert (await unlock(client, headers)).status_code == 402

    now = datetime.now(UTC)
    async with SessionLocal() as s:
        user = await s.scalar(select(User).where(User.email == BROKE))
        day_pass = await s.scalar(select(Plan).where(Plan.name == "Day pass"))
        s.add(UserPackage(user_id=user.id, plan_id=day_pass.id, starts_at=now, ends_at=now + day_pass.duration))
        await s.commit()

    assert (await unlock(client, headers)).status_code == 201
    assert (await client.get("/me", headers=headers)).json()["active_package"] == "Day pass"


async def test_unlock_unknown_or_taken_bike(client):
    headers = await auth_headers(client, RICH)
    assert (await unlock(client, headers, "BIKE-NOPE")).status_code == 404

    async with SessionLocal() as s:
        bike = await s.scalar(select(Bike).where(Bike.qr_code == "BIKE-B002"))
        bike.status = "maintenance"
        await s.commit()
    assert (await unlock(client, headers, "BIKE-B002")).json()["detail"] == "bike_unavailable"


async def test_rider_cannot_open_two_rides(client):
    headers = await auth_headers(client, RICH)
    assert (await unlock(client, headers, "BIKE-B001")).status_code == 201

    resp = await unlock(client, headers, "BIKE-B002")
    assert (resp.status_code, resp.json()["detail"]) == (409, "ride_already_open")
    async with SessionLocal() as s:
        assert (await s.scalar(select(Bike).where(Bike.qr_code == "BIKE-B002"))).status == "available"


async def test_concurrent_unlocks_of_one_bike_give_one_ride(client):
    async with SessionLocal() as s:
        broke = await s.scalar(select(User).where(User.email == BROKE))
        broke.wallet_cents = 100_000
        await s.commit()
    headers = [await auth_headers(client, RICH), await auth_headers(client, BROKE)]

    responses = await asyncio.gather(*(unlock(client, h) for h in headers))

    assert sorted(r.status_code for r in responses) == [201, 409]
    async with SessionLocal() as s:
        assert len((await s.scalars(select(Ride))).all()) == 1
