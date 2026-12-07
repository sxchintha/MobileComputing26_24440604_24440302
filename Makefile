.PHONY: help broker-setup broker-check up sim down ps logs db-reset migrate migration seed api test e2e bike netem

BACKEND = cd backend && uv run
# Includes the backend and bike containers.
COMPOSE_ALL = docker compose --profile app
# How a bike gets its commands, and how often it asks in poll mode.
mode ?= mqtt
interval ?= 5
# How the broker is secured: open (anyone may connect), auth (logins and topic rules) or tls (those, over TLS).
security ?= open
CERTS = $(CURDIR)/docker/mosquitto/certs
ifeq ($(security),open)
BROKER_ENV = MOSQUITTO_CONF=mosquitto.conf MQTT_AUTH=false MQTT_PORT=1883 MQTT_CA=
HOST_BROKER_ENV = BACKEND_MQTT_AUTH=false BACKEND_MQTT_PORT=1883 BACKEND_MQTT_CA= BIKE_MQTT_AUTH=false BIKE_MQTT_PORT=1883 BIKE_MQTT_CA=
else ifeq ($(security),auth)
BROKER_ENV = MOSQUITTO_CONF=secure.conf MQTT_AUTH=true MQTT_PORT=1883 MQTT_CA=
HOST_BROKER_ENV = BACKEND_MQTT_AUTH=true BACKEND_MQTT_PORT=1883 BACKEND_MQTT_CA= BIKE_MQTT_AUTH=true BIKE_MQTT_PORT=1883 BIKE_MQTT_CA=
else ifeq ($(security),tls)
BROKER_ENV = MOSQUITTO_CONF=secure.conf MQTT_AUTH=true MQTT_PORT=8883 MQTT_CA=/certs/ca.pem
HOST_BROKER_ENV = BACKEND_MQTT_AUTH=true BACKEND_MQTT_PORT=8883 BACKEND_MQTT_CA="$(CERTS)/ca.pem" BIKE_MQTT_AUTH=true BIKE_MQTT_PORT=8883 BIKE_MQTT_CA="$(CERTS)/ca.pem"
else
$(error security must be open, auth or tls)
endif
# Usage: $(DERIVE_BIKE_KEY) B001
DERIVE_BIKE_KEY = $(BACKEND) python -c 'import sys; from app.config import settings; from protocol.envelope import derive_bike_key; print(derive_bike_key(settings.command_master_key, sys.argv[1]))'

help: ## List targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F ':.*## ' '{printf "  %-10s %s\n", $$1, $$2}'

broker-setup: ## Make the broker's certificates and its bikes' logins (needs the database; then use security=auth or tls)
	docker/mosquitto/make_certs.sh
	$(BACKEND) python -m app.broker_users

up: ## Start Postgres, Mosquitto and the router (waits until healthy): make up security=open|auth|tls
	$(BROKER_ENV) docker compose up -d --build --wait

sim: ## Start everything, with the backend and bike B001 in Docker: make sim mode=poll interval=5 security=tls
	$(BACKEND) python -m app.set_mode B001 $(mode)
	key=$$($(DERIVE_BIKE_KEY) B001) && BIKE_KEY="$$key" BIKE_MODE=$(mode) BIKE_POLL_SECONDS=$(interval) $(BROKER_ENV) $(COMPOSE_ALL) up -d --build --wait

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
	cd backend && $(HOST_BROKER_ENV) uv run uvicorn app.main:app --reload --timeout-keep-alive 75 --timeout-graceful-shutdown 2

test: ## Run backend tests
	$(BACKEND) pytest -q

broker-check: ## Check that the broker enforces logins, topic rules and TLS: make broker-check security=auth|tls
	cd backend && PYTHONPATH=. uv run python -u ../experiments/scripts/check_broker.py

e2e: ## End-to-end unlock test through the containers (removes backend and bike afterwards)
	cd backend && PYTHONPATH=. uv run python -u ../experiments/scripts/e2e_unlock.py

bike: ## Run one simulated bike on the host: make bike id=B001 mode=longpoll
	@test -n "$(id)" || (echo 'usage: make bike id=B001 [mode=mqtt|poll|longpoll] [interval=5]' && exit 1)
	$(BACKEND) python -m app.set_mode $(id) $(mode)
	key=$$($(DERIVE_BIKE_KEY) $(id)) && cd backend && BIKE_ID=$(id) BIKE_KEY="$$key" BIKE_MODE=$(mode) BIKE_POLL_SECONDS=$(interval) $(HOST_BROKER_ENV) uv run python -m bike_simulator

netem: ## Apply a network profile: make netem p=weak3g (good4g|weak3g|lossy|outage|clear)
	@test -n "$(p)" || (echo 'usage: make netem p=<profile>' && exit 1)
	experiments/scripts/netem_profile.sh $(p)
