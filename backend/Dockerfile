# One image for the backend and the bike simulator; the Compose command picks which runs.
FROM python:3.14-slim

# The bike needs `ip` to send its traffic through the router.
RUN apt-get update && apt-get install -y --no-install-recommends iproute2 && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.6.6 /uv /bin/uv
ENV UV_PYTHON_DOWNLOADS=never PYTHONUNBUFFERED=1

WORKDIR /srv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

COPY alembic.ini ./
COPY app app
COPY protocol protocol
COPY bike_simulator bike_simulator
# Shared by the bike (edge detection) and the backend (cloud detection).
COPY theft_detection theft_detection
COPY migrations migrations

ENV PATH=/srv/.venv/bin:$PATH
