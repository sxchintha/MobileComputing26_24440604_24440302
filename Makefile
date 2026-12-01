.PHONY: help up down ps logs db-reset migrate migration seed api test netem

BACKEND = cd backend && uv run

help: ## List targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F ':.*## ' '{printf "  %-10s %s\n", $$1, $$2}'

up: ## Start Postgres, Mosquitto and the router (waits until healthy)
	docker compose up -d --build --wait

down: ## Stop the stack, keeping data
	docker compose down

ps: ## Show stack status
	docker compose ps

logs: ## Follow stack logs
	docker compose logs -f

db-reset: ## DELETE all database data, then migrate and seed
	docker compose down -v
	$(MAKE) up migrate seed

migrate: ## Apply database migrations
	$(BACKEND) alembic upgrade head

migration: ## Autogenerate a migration: make migration m="add alerts"
	@test -n "$(m)" || (echo 'usage: make migration m="message"' && exit 1)
	$(BACKEND) alembic revision --autogenerate -m "$(m)"

seed: ## Seed development data (skips if already seeded)
	$(BACKEND) python -m app.seed

api: ## Run the backend with auto-reload on localhost:8000
	$(BACKEND) uvicorn app.main:app --reload

test: ## Run backend tests
	$(BACKEND) pytest -q

netem: ## Apply a network profile: make netem p=weak3g (good4g|weak3g|lossy|outage|clear)
	@test -n "$(p)" || (echo 'usage: make netem p=<profile>' && exit 1)
	experiments/scripts/netem_profile.sh $(p)
