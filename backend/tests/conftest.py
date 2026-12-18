import os

TEST_DB = "bikeshare_test"
# TEST_POSTGRES_PORT is for machines where another PostgreSQL already uses 5432.
TEST_PORT = os.environ.get("TEST_POSTGRES_PORT", "5432")
os.environ["BACKEND_DATABASE_URL"] = f"postgresql+asyncpg://bikeshare:bikeshare@localhost:{TEST_PORT}/{TEST_DB}"
os.environ.setdefault("BACKEND_JWT_SECRET", "test-only-secret-at-least-32-bytes-long")
# Fixed rather than defaults, so a developer's .env cannot change what the tests check.
os.environ.update(
    BACKEND_COMMAND_MASTER_KEY="test-only-master-key",
    BACKEND_COMMAND_SIGNING="true",
    BACKEND_COMMAND_TTL_SECONDS="30",
    BACKEND_ACK_GRACE_SECONDS="5",
    BACKEND_UNLOCK_QOS="1",
    BACKEND_MQTT_HOST="localhost",
    BACKEND_MQTT_PORT="1883",
    BACKEND_MQTT_CLIENT_ID="bikeshare-backend-test",
)

import asyncpg  # noqa: E402
import pytest  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from app.config import settings  # noqa: E402
from app.db import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Base  # noqa: E402
from app.seed import TEST_PASSWORD, seed  # noqa: E402


async def create_database_if_missing() -> None:
    url = make_url(settings.database_url)
    conn = await asyncpg.connect(
        user=url.username, password=url.password, host=url.host, port=url.port, database="postgres"
    )
    try:
        if not await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", url.database):
            await conn.execute(f'CREATE DATABASE "{url.database}"')
    finally:
        await conn.close()


@pytest.fixture(scope="session", autouse=True)
async def database():
    await create_database_if_missing()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield
    await engine.dispose()


@pytest.fixture(autouse=True)
async def seeded(database):
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    async with SessionLocal() as session:
        await seed(session)


@pytest.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def auth_headers(client: AsyncClient, email: str) -> dict[str, str]:
    resp = await client.post("/auth/login", json={"email": email, "password": TEST_PASSWORD})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['token']}"}
