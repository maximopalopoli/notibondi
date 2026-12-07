.PHONY: up migrate app-role gtfs import holidays import-docker holidays-docker dev lint test check fmt pilot track tiles image

up:
	docker compose up -d --wait db

migrate:
	uv run alembic upgrade head

app-role:
	uv run python -m notibondi.app_role

gtfs:
	uv run python -m notibondi.download_gtfs data/gtfs.zip

import:
	uv run python -m notibondi.importer data/gtfs.zip

holidays:
	uv run python -m notibondi.holidays holidays.csv

# The same imports from the app image, as on a server without uv. The data
# never goes into the image (.dockerignore): it comes in read-only at run time
import-docker:
	docker compose run --rm -v $(CURDIR)/data:/data:ro app python -m notibondi.importer /data/gtfs.zip

holidays-docker:
	docker compose run --rm -v $(CURDIR)/holidays.csv:/data/holidays.csv:ro app python -m notibondi.holidays /data/holidays.csv

dev:
	uv run uvicorn notibondi.main:app --reload

# The app image, stamped with the commit (-dirty with uncommitted changes),
# which /health shows
image:
	GIT_SHA=$$(git describe --always --dirty) docker compose build app

lint:
	uv run ruff check .
	uv run ruff format --check .

test:
	uv run pytest

check: lint test

fmt:
	uv run ruff check --fix .
	uv run ruff format .

# static/line_colors.css, from src/notibondi/line_colors.csv (after editing it)
colors:
	uv run python -m notibondi.line_colors

pilot:
	uv run python pilot/recorder.py

track:
	uv run python pilot/tracker.py

# The map of the AMBA, cut from Protomaps' daily world build (tiles.py).
# Needs the pmtiles CLI (github.com/protomaps/go-pmtiles) in the PATH.
# BUILD is a date with a build: https://maps.protomaps.com/builds
# make tiles BUILD=20261118 NAME=amba-2026-11
AMBA_BBOX = -60.98,-35.19,-57.72,-34.04
tiles:
	pmtiles extract https://build.protomaps.com/$(BUILD).pmtiles data/tiles/$(NAME).pmtiles --bbox=$(AMBA_BBOX)
