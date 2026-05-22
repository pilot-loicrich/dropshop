.PHONY: up down build restart logs shell migrate makemigrations createsuperuser \
        sync-products test prod-up prod-down

# ── Développement ─────────────────────────────────────────────────────────────
up:
	docker-compose up -d

down:
	docker-compose down

build:
	docker-compose build --no-cache

restart:
	docker-compose restart

logs:
	docker-compose logs -f

logs-web:
	docker-compose logs -f web

logs-celery:
	docker-compose logs -f celery celery-beat

# ── Django ─────────────────────────────────────────────────────────────────────
migrate:
	docker-compose exec web python manage.py migrate

makemigrations:
	docker-compose exec web python manage.py makemigrations

createsuperuser:
	docker-compose exec web python manage.py createsuperuser

shell:
	docker-compose exec web python manage.py shell_plus

collectstatic:
	docker-compose exec web python manage.py collectstatic --noinput

# ── Workers ───────────────────────────────────────────────────────────────────
sync-products:
	docker-compose exec web python manage.py sync_products

# ── Tests ─────────────────────────────────────────────────────────────────────
test:
	docker-compose exec web pytest --cov=apps --cov-report=term-missing

# ── Production ───────────────────────────────────────────────────────────────
prod-up:
	docker-compose -f docker-compose.yml -f docker-compose.prod.yml up -d

prod-down:
	docker-compose -f docker-compose.yml -f docker-compose.prod.yml down

prod-build:
	docker-compose -f docker-compose.yml -f docker-compose.prod.yml build --no-cache
