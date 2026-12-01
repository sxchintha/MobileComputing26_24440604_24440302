from fastapi import FastAPI

from app.routers import auth, rides

app = FastAPI(title="Bike-share backend")
app.include_router(auth.router)
app.include_router(rides.router)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}
