.PHONY: help up down up-win down-win logs build build-win migrate revision seed api-shell db-shell web-shell fmt lint test

# За замовчуванням docker-compose.yml (Mac ARM + емульований amd64 для api).
COMPOSE_WIN := -f docker-compose.windows-intel.yml

help:
	@echo "Common targets:"
	@echo "  up          Start the full stack (db + api + web) via docker compose"
	@echo "  up-win      Same stack using docker-compose.windows-intel.yml (Intel/amd64 без QEMU)"
	@echo "  down        Stop and remove containers"
	@echo "  logs        Tail logs from all services"
	@echo "  build-win   Build images for docker-compose.windows-intel.yml"
	@echo "  down-win    Stop stack started with up-win"
	@echo "  rebuild     docker compose down, build, up -d (reloads root .env)"
	@echo "  rebuild-win Same for docker-compose.windows-intel.yml"
	@echo "  compose-config  Resolved compose YAML + DB env lines + override hints"
	@echo "  compose-env-check  Only POSTGRES_* / DATABASE_URL (what api/db use)"
	@echo "  migrate     Run alembic upgrade head inside the api container"
	@echo "  revision m='msg'  Autogenerate alembic revision"
	@echo "  seed        Load Kansas seed agencies + sample feeds"
	@echo "  api-shell   Shell into the api container"
	@echo "  db-shell    psql into the db container"
	@echo "  web-shell   Shell into the web container"

up:
	docker compose up -d

down:
	docker compose down

up-win:
	docker compose $(COMPOSE_WIN) up -d

down-win:
	docker compose $(COMPOSE_WIN) down

rebuild:
	docker compose down
	docker compose build
	docker compose up -d

rebuild-win:
	docker compose $(COMPOSE_WIN) down
	docker compose $(COMPOSE_WIN) build
	docker compose $(COMPOSE_WIN) up -d

compose-config:
	@echo "=== Compose project directory: $(CURDIR)"
	@echo "=== Interpolation sources: $(CURDIR)/.env  +  exported vars in THIS shell (shell wins)"
	@echo "=== To fix wrong user/password: edit POSTGRES_USER, POSTGRES_PASSWORD, POSTGRES_DB in ./.env"
	@echo "=== (the api DATABASE_URL line in .env is NOT used by compose — only POSTGRES_*)"
	@shell_overrides=$$(printenv | grep -E '^(POSTGRES_USER|POSTGRES_PASSWORD|POSTGRES_DB|DATABASE_URL)=' || true); \
	if [ -n "$$shell_overrides" ]; then \
	  echo ""; echo "WARNING — these exported variables override ./.env. Unset them if unintended:"; \
	  echo "$$shell_overrides" | sed 's/^/  /'; echo ""; \
	fi
	docker compose config
	@echo ""
	@echo "=== Lines mentioning DB connection (grep):"
	@docker compose config 2>/dev/null | grep -E 'DATABASE_URL|POSTGRES_USER|POSTGRES_PASSWORD|POSTGRES_DB' || true

compose-env-check:
	@echo "Project: $(CURDIR)  |  Edit: $(CURDIR)/.env"
	@docker compose config 2>/dev/null | grep -E 'DATABASE_URL|POSTGRES_USER|POSTGRES_PASSWORD|POSTGRES_DB' || true
	@echo ""
	@echo "After 'make up', runtime check:  docker compose exec api printenv DATABASE_URL"

logs:
	docker compose logs -f --tail=200

build:
	docker compose build

build-win:
	docker compose $(COMPOSE_WIN) build

migrate:
	docker compose exec api alembic upgrade head

revision:
	@if [ -z "$(m)" ]; then echo "Usage: make revision m='your message'"; exit 1; fi
	docker compose exec api alembic revision --autogenerate -m "$(m)"

seed:
	docker compose exec api python -m app.scripts.seed

api-shell:
	docker compose exec api bash

db-shell:
	docker compose exec db psql -U $${POSTGRES_USER:-transit} -d $${POSTGRES_DB:-transit}

web-shell:
	docker compose exec web sh

fmt:
	docker compose exec api ruff check --fix app
	docker compose exec api ruff format app

lint:
	docker compose exec api ruff check app
