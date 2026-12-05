.PHONY: help up sim down ps logs db-reset migrate migration seed api test e2e bike netem

BACKEND = cd backend && uv run
# Includes the backend and bike containers.
COMPOSE_ALL = docker compose --profile app
# How a bike gets its commands, and how often it asks in poll mode.
mode ?= mqtt
interval ?= 5
# Usage: $(DERIVE_BIKE_KEY) B001
DERIVE_BIKE_KEY = $(BACKEND) python -c 'import sys; from app.config import settings; from protocol.envelope import derive_bike_key; print(derive_bike_key(settings.command_master_key, sys.argv[1]))'

help: ## List targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F ':.*## ' '{printf "  %-10s %s\n", $$1, $$2}'

up: ## Start Postgres, Mosquitto and the router (waits until healthy)
	docker compose up -d --build --wait

sim: ## Start everything, with the backend and bike B001 in Docker: make sim mode=poll interval=5
	$(BACKEND) python -m app.set_mode B001 $(mode)
	key=$$($(DERIVE_BIKE_KEY) B001) && BIKE_KEY="$$key" BIKE_MODE=$(mode) BIKE_POLL_SECONDS=$(interval) $(COMPOSE_ALL) up -d --build --wait

down: ## Stop the stack, keeping data
	$(COMPOSE_ALL) down

ps: ## Show stack status
	$(COMPOSE_ALL) ps

logs: ## Follow stack logs
	$(COMPOSE_ALL) logs -f

db-reset: ## DELETE all database and bike data, then migrate and seed
	$(COMPOSE_ALL) down -v
	$(MAKE) up migrate seed

migrate: ## Apply database migrations
	$(BACKEND) alembic upgrade head

migration: ## Autogenerate a migration: make migration m="add alerts"
	@test -n "$(m)" || (echo 'usage: make migration m="message"' && exit 1)
	$(BACKEND) alembic revision --autogenerate -m "$(m)"

seed: ## Seed development data (skips if already seeded)
	$(BACKEND) python -m app.seed

api: ## Run the backend with auto-reload on localhost:8000
	$(BACKEND) uvicorn app.main:app --reload --timeout-keep-alive 75 --timeout-graceful-shutdown 2

test: ## Run backend tests
	$(BACKEND) pytest -q

e2e: ## End-to-end unlock test through the containers (removes backend and bike afterwards)
	cd backend && PYTHONPATH=. uv run python -u ../experiments/scripts/e2e_unlock.py

bike: ## Run one simulated bike on the host: make bike id=B001 mode=longpoll
	@test -n "$(id)" || (echo 'usage: make bike id=B001 [mode=mqtt|poll|longpoll] [interval=5]' && exit 1)
	$(BACKEND) python -m app.set_mode $(id) $(mode)
	key=$$($(DERIVE_BIKE_KEY) $(id)) && cd backend && BIKE_ID=$(id) BIKE_KEY="$$key" BIKE_MODE=$(mode) BIKE_POLL_SECONDS=$(interval) uv run python -m bike_simulator

netem: ## Apply a network profile: make netem p=weak3g (good4g|weak3g|lossy|outage|clear)
	@test -n "$(p)" || (echo 'usage: make netem p=<profile>' && exit 1)
	experiments/scripts/netem_profile.sh $(p)
