import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.mqtt import run_bridge
from app.reconcile import run_sweeper
from app.routers import auth, rides


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
    tasks = [asyncio.create_task(run_bridge()), asyncio.create_task(run_sweeper())]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(title="Bike-share backend", lifespan=lifespan)
app.include_router(auth.router)
app.include_router(rides.router)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}
