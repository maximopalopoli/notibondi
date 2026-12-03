# Stage 1: install the dependencies and the app into .venv with uv.
# Dependencies go first, so code changes don't reinstall them.
FROM ghcr.io/astral-sh/uv:python3.14-trixie-slim AS builder
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

COPY README.md LICENSE ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable


# Stage 2: a clean Python image with only .venv, run by a non-root user.
FROM python:3.14-slim-trixie
RUN useradd --system --no-create-home --shell /usr/sbin/nologin app
WORKDIR /app

COPY --from=builder /app/.venv /app/.venv
COPY alembic.ini ./
COPY migrations ./migrations

# The commit, for /health (Settings.git_sha). Last, because it changes on every
# commit and every layer after it is rebuilt: `make image` passes it
ARG GIT_SHA=dev
LABEL org.opencontainers.image.revision=$GIT_SHA
ENV GIT_SHA=$GIT_SHA

ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
USER app
EXPOSE 8000

# A single worker: each one would start its own background tasks.
CMD ["uvicorn", "notibondi.main:app", "--host", "0.0.0.0", "--port", "8000"]
