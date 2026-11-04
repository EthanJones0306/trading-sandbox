# syntax=docker/dockerfile:1
# Trading sandbox: the dashboard server and the live runner share this image.
#   docker compose build            (see docs/docker.md)

# ---- stage 1: build the dashboard (frontend/dist) ---------------------------
FROM node:24.22.2-alpine3.24 AS frontend
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---- stage 2: Python runtime ------------------------------------------------
FROM python:3.14.10-slim-trixie

# The user the containers run as. Match it to your host user on Linux so files written
# into the bind-mounted ./data and ./results stay yours (SANDBOX_UID/SANDBOX_GID in compose).
ARG APP_UID=1000
ARG APP_GID=1000

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Runtime dependencies only (pyproject.toml: requests; the `llm` extra: anthropic).
# The package itself is not pip-installed: the server finds the dashboard at
# <repo>/frontend/dist relative to sandbox/, so the source lives at /app/sandbox.
RUN pip install "requests==2.34.2" "anthropic==2.3.0"

RUN groupadd --gid "${APP_GID}" sandbox \
 && useradd --uid "${APP_UID}" --gid "${APP_GID}" --create-home --shell /usr/sbin/nologin sandbox \
 && mkdir -p /app/data/live /app/results \
 && chown -R "${APP_UID}:${APP_GID}" /app/data /app/results

WORKDIR /app
COPY --chown=root:root sandbox/ /app/sandbox/
COPY --from=frontend --chown=root:root /build/dist/ /app/frontend/dist/

USER sandbox
EXPOSE 8765
CMD ["python", "-m", "sandbox", "serve", "--host", "0.0.0.0", "--port", "8765", "--results", "/app/results"]
