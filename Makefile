# Emotion Clip Studio. `make help` lists the targets. The API, worker and frontend run natively
# (Docker on macOS can't use the Apple GPU); Postgres and Redis run in Docker.

SHELL := /bin/bash
# Pass .env to native processes so Google ADC sees its standard credential variable.
UV := uv --directory backend run $(if $(wildcard .env),--env-file "$(CURDIR)/.env")
PNPM := cd frontend && corepack pnpm
# two workers: speaker splits on their own queue, so scans and builds never wait behind one
WORKER_SPLITS := $(UV) dramatiq emotion_clips.worker.tasks --processes 1 --threads 1 --queues speakers
WORKER_JOBS := $(UV) dramatiq emotion_clips.worker.tasks --processes 1 --threads 1 --queues default

.DEFAULT_GOAL := help
.PHONY: help setup up down db api worker worker-ping web dev legacy-app check gen-api migration db-copy backup remote-worker pilot-dashboard training-worker

help: ## every target
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  make %-12s %s\n", $$1, $$2}'

setup: ## backend with ML models, frontend packages (first time: several minutes)
	uv --directory backend sync
	$(PNPM) install

up: ## Postgres + Redis in Docker (127.0.0.1 only)
	docker compose up -d --wait

down: ## stop Postgres + Redis (data stays in the Docker volumes)
	docker compose stop

db: up ## start Docker, migrate, seed tenants and users
	$(UV) emotion-clips db upgrade
	$(UV) emotion-clips db seed

api: ## the API on http://127.0.0.1:8000 (reloads on code changes)
	$(UV) uvicorn emotion_clips.api.main:app --host 127.0.0.1 --port 8000 --reload --reload-dir src

worker: ## the job workers (splits; scans and builds), unless the background service runs them
	@if launchctl list 2>/dev/null | grep -q com.littra.emotion-clips.worker; then \
	  echo "The worker runs as a background service (make worker-service-status); not starting another."; \
	else $(MAKE) --no-print-directory worker-run; fi

worker-run: ## the two job workers in this terminal (what the service runs)
	@trap 'kill 0' INT TERM EXIT; $(WORKER_SPLITS) & $(WORKER_JOBS) & wait

worker-service-install: ## run the workers in the background (start at login, restart if stopped)
	@scripts/worker-service.sh install

worker-service-uninstall: ## back to make dev running the workers
	@scripts/worker-service.sh uninstall

worker-service-restart: ## load new code into the background workers
	@scripts/worker-service.sh restart

worker-service-status: ## is the background worker running?
	@scripts/worker-service.sh status

worker-service-logs: ## follow the background worker's output
	@scripts/worker-service.sh logs

worker-ping: ## check that a running worker receives jobs
	$(UV) python -c "from emotion_clips.worker.tasks import ping; ping.send('ping from make')"

remote-worker: ## coordinate GPU/CPU pods (run outside the disposable pods)
	$(UV) python -m emotion_clips.worker.remote coordinate

pilot-dashboard: ## local IndicF5 checkpoint and comparison dashboard (does not launch a pod)
	$(UV) python ../experiments/indicf5-pilot/control.py serve

web: ## the frontend on http://127.0.0.1:5173
	$(PNPM) dev

dev: up ## everything: Docker, migrations, API, workers, remote GPU coordinator, frontend; Ctrl+C stops all
	$(UV) emotion-clips db upgrade
	@trap 'kill 0' INT TERM EXIT; \
	  $(MAKE) --no-print-directory api & \
	  $(MAKE) --no-print-directory worker & \
	  $(MAKE) --no-print-directory remote-worker & \
	  $(MAKE) --no-print-directory web & \
	  wait

legacy-app: ## the prototype UI, until the React app covers its flow
	$(UV) emotion-clips app

check: ## lint, type checks, tests (what CI runs)
	$(UV) ruff check
	$(UV) ruff format --check
	$(UV) mypy src
	$(UV) pytest -q
	$(PNPM) lint
	$(PNPM) format:check
	$(PNPM) typecheck
	$(PNPM) test

gen-api: ## regenerate frontend/src/api/schema.d.ts from the API
	$(UV) python -c "import json; from emotion_clips.api.main import create_app; print(json.dumps(create_app().openapi()))" > frontend/openapi.json
	$(PNPM) gen-api
	$(PNPM) exec prettier --write src/api/schema.d.ts

migration: ## new Alembic migration from the models: make migration m="what changed"
	$(UV) python -c "import sys; from alembic import command; from emotion_clips.db.session import alembic_config; command.revision(alembic_config(), message=sys.argv[1], autogenerate=True)" "$(m)"

db-copy: ## copy the whole database to the empty one in EMOTION_CLIPS_NEW_DB (.env)
	$(UV) emotion-clips db copy

backup: ## pg_dump into data/backups/
	@mkdir -p data/backups
	docker exec emotion-clips-db pg_dump -U emotion emotion_clips | gzip > data/backups/emotion_clips-$$(date +%Y%m%d-%H%M%S).sql.gz
	@ls -1t data/backups | head -1

training-worker: ## coordinate training and checkpoint tests from Remote Processing
	$(UV) python -m emotion_clips.worker.training
