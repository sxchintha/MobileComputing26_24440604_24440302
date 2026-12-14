.PHONY: help broker-setup broker-check up sim down ps logs db-reset migrate migration seed api test e2e exp1-smoke exp1 exp1-summary exp1-keepalive exp1-keepalive-summary exp1-clear exp2-data exp2-offline exp2-smoke exp2 theft-reset bike netem

BACKEND = cd backend && uv run
EXP2_LIVE = cd backend && PYTHONPATH=. uv run --with matplotlib python -u ../experiments/scripts/exp2_live.py
EXP1 = cd backend && PYTHONPATH=. uv run python -u ../experiments/scripts/exp1_unlock.py
EXP1_SUMMARY = $(BACKEND) python ../experiments/scripts/exp1_summary.py
EXP1_TRAFFIC = $(BACKEND) python ../experiments/scripts/exp1_traffic.py
# The keepalive sweep is its own run, with its own data, so that the main run stays as it was.
KEEPALIVE_VARIANTS = mqtt-qos1-ka10 mqtt-qos1-ka20 mqtt-qos1-ka30
KEEPALIVE_DATA = ../experiments/data/exp1_keepalive
KEEPALIVE_RESULTS = ../experiments/results/exp1_keepalive
# A new folder for each trial, so that an earlier trial's results are not taken as already done.
SMOKE := ../experiments/data/smoke/$(shell date +%Y%m%d-%H%M%S)
ARCHIVE := experiments/archive/$(shell date +%Y%m%d-%H%M%S)
# Includes the backend and bike containers.
COMPOSE_ALL = docker compose --profile app
# How a bike gets its commands, and how often it asks in poll mode.
mode ?= mqtt
interval ?= 5
# Theft detection on the simulated bike: make sim scenario=theft rule=gps_only speed=4
theft ?= false
scenario ?=
rule ?= fusion
# Where theft is decided: edge (on the bike) or cloud (on the backend, from streamed samples).
detect ?= edge
speed ?= 1
THEFT_ENV = BIKE_THEFT=$(theft) BIKE_SCENARIO=$(scenario) BIKE_DETECTION_RULE=$(rule) BIKE_DETECTION_MODE=$(detect) BIKE_SCENARIO_SPEED=$(speed)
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
	@grep -E '^[a-z0-9-]+:.*## ' $(MAKEFILE_LIST) | awk -F ':.*## ' '{printf "  %-13s %s\n", $$1, $$2}'

broker-setup: ## Make the certificates and the broker's logins (needs the database; then use security=auth or tls)
	docker/mosquitto/make_certs.sh
	$(BACKEND) python -m app.broker_users

up: ## Start Postgres, Mosquitto and the router (waits until healthy): make up security=open|auth|tls
	$(SECURITY_ENV) docker compose up -d --build --wait

sim: ## Start everything, with the backend and bike B001 in Docker: make sim mode=poll interval=5 security=tls [scenario=theft rule=fusion detect=edge|cloud speed=1]
	$(BACKEND) python -m app.set_mode B001 $(mode)
	key=$$($(DERIVE_BIKE_KEY) B001) && BIKE_KEY="$$key" BIKE_MODE=$(mode) BIKE_POLL_SECONDS=$(interval) $(THEFT_ENV) $(SECURITY_ENV) $(COMPOSE_ALL) up -d --build --wait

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

exp1-smoke: ## Short trial of Experiment 1 and its traffic summary (a few minutes)
	$(EXP1) --runs 2 --variants mqtt-qos1 poll-5s --profiles good4g outage --out $(SMOKE)/unlocks.csv
	$(EXP1) --idle 60 --variants mqtt-qos1 poll-5s --profiles good4g --out $(SMOKE)/unlocks.csv
	$(EXP1_SUMMARY) $(SMOKE)/unlocks.csv --out $(SMOKE)/summary.csv
	$(EXP1_TRAFFIC) $(SMOKE)/unlocks_pcap --out $(SMOKE)/traffic.csv

exp1: ## Run all of Experiment 1 (about 32 h): unlocks, idle traffic, longer expiry. Run again to continue
	$(EXP1)
	$(EXP1) --idle 600
	$(EXP1) --variants poll-30s poll-60s --profiles good4g --ttl 90

exp1-summary: ## Summarize Experiment 1's unlocks and traffic as CSV in experiments/results/exp1/
	$(EXP1_SUMMARY) ../experiments/data/exp1/unlocks.csv
	$(EXP1_TRAFFIC) ../experiments/data/exp1/unlocks_pcap

exp1-keepalive: ## Keepalive sweep for MQTT QoS 1 (about 4.5 h): unlocks, then idle traffic. Run again to continue
	$(EXP1) --variants $(KEEPALIVE_VARIANTS) --profiles good4g lossy outage --out $(KEEPALIVE_DATA)/unlocks.csv
	$(EXP1) --idle 600 --variants $(KEEPALIVE_VARIANTS) --profiles good4g lossy --out $(KEEPALIVE_DATA)/unlocks.csv

exp1-keepalive-summary: ## Summarize the keepalive sweep as CSV in experiments/results/exp1_keepalive/
	$(EXP1_SUMMARY) $(KEEPALIVE_DATA)/unlocks.csv --out $(KEEPALIVE_RESULTS)/summary.csv
	$(EXP1_TRAFFIC) $(KEEPALIVE_DATA)/unlocks_pcap --out $(KEEPALIVE_RESULTS)/traffic.csv

exp2-data: ## Experiment 2: download the GPS drift and motion datasets, measure drift, compose scenarios
	$(BACKEND) --with pyproj python -u ../experiments/scripts/exp2_data.py

exp2-offline: ## Experiment 2: sweep the detection thresholds over the scenarios (about 1 min); CSV and plots in experiments/results/exp2/
	$(BACKEND) --with matplotlib python ../experiments/scripts/exp2_offline.py

exp1-clear: ## Move earlier Experiment 1 results to experiments/archive/, so the next run starts from zero
	@if pgrep -f '[e]xp1_unlock' >/dev/null; then echo 'an experiment is running; stop it first' >&2; exit 1; fi
	@set -e; moved=; \
	for item in experiments/data/exp1 experiments/data/smoke experiments/results/exp1 exp1.log; do \
		[ -e $$item ] || continue; \
		mkdir -p $(ARCHIVE)/$$(dirname $$item); \
		mv $$item $(ARCHIVE)/$$item; \
		moved=yes; \
	done; \
	if [ -n "$$moved" ]; then echo 'moved to $(ARCHIVE)'; else echo 'nothing to clear'; fi

bike: ## Run one simulated bike on the host: make bike id=B001 mode=longpoll [scenario=theft rule=fusion detect=edge|cloud speed=1]
	@test -n "$(id)" || (echo 'usage: make bike id=B001 [mode=mqtt|poll|longpoll] [interval=5]' && exit 1)
	$(BACKEND) python -m app.set_mode $(id) $(mode)
	key=$$($(DERIVE_BIKE_KEY) $(id)) && cd backend && BIKE_ID=$(id) BIKE_KEY="$$key" BIKE_MODE=$(mode) BIKE_POLL_SECONDS=$(interval) $(THEFT_ENV) $(HOST_SECURITY_ENV) uv run python -m bike_simulator

exp2-smoke: ## Experiment 2 live, short: one theft, edge and cloud, good4g and outage (about 8 min; needs make sim)
	$(EXP2_LIVE) --smoke

exp2: ## Experiment 2 live: 5 carried + 5 towed thefts x edge/cloud x 4 profiles, plus idle bytes (about 2.5 h; needs make sim)
	$(EXP2_LIVE)

theft-reset: ## Development: close B001's theft alerts, unfreeze it and clear the Docker bike's saved state
	$(BACKEND) python -m app.theft_reset B001
	$(COMPOSE_ALL) rm -sf bike
	docker run --rm -v bikeshare_bike_state:/data busybox rm -f /data/B001.json /data/B001.tmp /data/B001.area.json

netem: ## Apply a network profile: make netem p=weak3g (good4g|weak3g|lossy|outage|clear)
	@test -n "$(p)" || (echo 'usage: make netem p=<profile>' && exit 1)
	experiments/scripts/netem_profile.sh $(p)
