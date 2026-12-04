# Base images pinned by the digest of their multi-arch index (amd64 and arm64),
# not just the tag: a tag moves every time its maintainers rebuild it, so the
# same Dockerfile could build a different image next month. The tag stays for
# humans; Docker uses the digest. The cost is that security fixes don't come
# by themselves: bump the digests on purpose (`docker pull` the tag and copy
# the `Digest:` line it prints, which is the index's).

# Stage 1: install the dependencies and the app into .venv with uv.
# Dependencies go first, so code changes don't reinstall them.
FROM ghcr.io/astral-sh/uv:python3.14-trixie-slim@sha256:43543ac0088cb17d2d690ee9a837bbabbdf4a7ca688789514390ef5839cb4401 AS builder
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

COPY README.md LICENSE ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable


# Stage 2: a clean Python image with only .venv, run by a non-root user.
FROM python:3.14-slim-trixie@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604
# Debian's security fixes newer than the pinned base: on 2026-12-04 the newest
# python image still had openssl 3.5.9, and trixie-security had 3.5.10 (7 HIGH
# in trivy). The price is that this layer depends on the build day. And the
# cache keeps it as it was: to get newer fixes, `docker compose build
# --no-cache app` (CI builds from scratch anyway)
RUN apt-get update \
    && apt-get upgrade --yes --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*
# The image's pip: the app never uses it (uv built .venv in the other stage),
# and its vendored urllib3, msgpack and setuptools were all 8 Python findings
# of the first trivy scan (2026-12-04). 7 MB less, too
RUN python -m pip uninstall --yes pip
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
