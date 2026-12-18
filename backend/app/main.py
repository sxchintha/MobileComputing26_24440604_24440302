import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.mqtt import Inbox, run_bridge
from app.reconcile import run_sweeper
from app.routers import alerts, auth, bikes, geofences, ops, rides


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    tasks = [asyncio.create_task(run_bridge(app.state.inbox)), asyncio.create_task(run_sweeper())]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(title="Bike-share backend", lifespan=lifespan)
# One inbox for MQTT and HTTP, so a bike's status order holds when its delivery mode is switched.
app.state.inbox = Inbox()
app.include_router(auth.router)
app.include_router(bikes.router)
app.include_router(rides.router)
app.include_router(geofences.router)
app.include_router(alerts.router)
app.include_router(ops.router)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}
