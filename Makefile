.PHONY: help broker-setup broker-check up sim down ps logs db-reset migrate migration seed api test e2e bike netem

BACKEND = cd backend && uv run
# Includes the backend and bike containers.
COMPOSE_ALL = docker compose --profile app
# How a bike gets its commands, and how often it asks in poll mode.
mode ?= mqtt
interval ?= 5
# How bikes' traffic is secured: open (anyone may use the broker), auth (broker logins and topic rules) or tls
# (those, with TLS on the broker and HTTPS on the backend).
security ?= open
CERTS = $(CURDIR)/docker/mosquitto/certs
ifeq ($(security),open)
BROKER_CONF = mosquitto.conf
MQTT_AUTH = false
else ifneq ($(filter $(security),auth tls),)
BROKER_CONF = secure.conf
MQTT_AUTH = true
else
$(error security must be open, auth or tls)
endif
# TLS covers both ways a bike gets commands: MQTT on port 8883, and HTTPS for polling and long-polling.
ifeq ($(security),tls)
MQTT_PORT = 8883
# Paths inside the containers.
TLS_ENV = MQTT_CA=/certs/ca.pem API_CA=/certs/ca.pem API_CERT=/certs/backend.pem API_KEY=/certs/backend.key API_URL=https://172.31.0.12:8000
HOST_TLS_ENV = BACKEND_MQTT_CA="$(CERTS)/ca.pem" BIKE_MQTT_CA="$(CERTS)/ca.pem" BIKE_API_CA="$(CERTS)/ca.pem" UVICORN_SSL_CERTFILE="$(CERTS)/backend.pem" UVICORN_SSL_KEYFILE="$(CERTS)/backend.key" BIKE_API_URL=https://localhost:8000
else
MQTT_PORT = 1883
TLS_ENV = MQTT_CA= API_CA= API_CERT= API_KEY= API_URL=
HOST_TLS_ENV = BACKEND_MQTT_CA= BIKE_MQTT_CA= BIKE_API_CA= UVICORN_SSL_CERTFILE= UVICORN_SSL_KEYFILE= BIKE_API_URL=http://localhost:8000
endif
# For the containers, and for a backend or bike run on this machine.
SECURITY_ENV = MOSQUITTO_CONF=$(BROKER_CONF) MQTT_AUTH=$(MQTT_AUTH) MQTT_PORT=$(MQTT_PORT) $(TLS_ENV)
HOST_SECURITY_ENV = BACKEND_MQTT_AUTH=$(MQTT_AUTH) BIKE_MQTT_AUTH=$(MQTT_AUTH) BACKEND_MQTT_PORT=$(MQTT_PORT) BIKE_MQTT_PORT=$(MQTT_PORT) $(HOST_TLS_ENV)
# Usage: $(DERIVE_BIKE_KEY) B001
DERIVE_BIKE_KEY = $(BACKEND) python -c 'import sys; from app.config import settings; from protocol.envelope import derive_bike_key; print(derive_bike_key(settings.command_master_key, sys.argv[1]))'

help: ## List targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F ':.*## ' '{printf "  %-10s %s\n", $$1, $$2}'

broker-setup: ## Make the certificates and the broker's logins (needs the database; then use security=auth or tls)
	docker/mosquitto/make_certs.sh
	$(BACKEND) python -m app.broker_users

up: ## Start Postgres, Mosquitto and the router (waits until healthy): make up security=open|auth|tls
	$(SECURITY_ENV) docker compose up -d --build --wait

sim: ## Start everything, with the backend and bike B001 in Docker: make sim mode=poll interval=5 security=tls
	$(BACKEND) python -m app.set_mode B001 $(mode)
	key=$$($(DERIVE_BIKE_KEY) B001) && BIKE_KEY="$$key" BIKE_MODE=$(mode) BIKE_POLL_SECONDS=$(interval) $(SECURITY_ENV) $(COMPOSE_ALL) up -d --build --wait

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
	cd backend && $(HOST_SECURITY_ENV) uv run uvicorn app.main:app --reload --timeout-keep-alive 75 --timeout-graceful-shutdown 2

test: ## Run backend tests
	$(BACKEND) pytest -q

broker-check: ## Check broker logins, topic rules, TLS and the backend's HTTPS (with the broker secured)
	cd backend && PYTHONPATH=. uv run python -u ../experiments/scripts/check_broker.py

e2e: ## End-to-end unlock test through the containers (removes backend and bike afterwards)
	cd backend && PYTHONPATH=. uv run python -u ../experiments/scripts/e2e_unlock.py

bike: ## Run one simulated bike on the host: make bike id=B001 mode=longpoll
	@test -n "$(id)" || (echo 'usage: make bike id=B001 [mode=mqtt|poll|longpoll] [interval=5]' && exit 1)
	$(BACKEND) python -m app.set_mode $(id) $(mode)
	key=$$($(DERIVE_BIKE_KEY) $(id)) && cd backend && BIKE_ID=$(id) BIKE_KEY="$$key" BIKE_MODE=$(mode) BIKE_POLL_SECONDS=$(interval) $(HOST_SECURITY_ENV) uv run python -m bike_simulator

netem: ## Apply a network profile: make netem p=weak3g (good4g|weak3g|lossy|outage|clear)
	@test -n "$(p)" || (echo 'usage: make netem p=<profile>' && exit 1)
	experiments/scripts/netem_profile.sh $(p)
