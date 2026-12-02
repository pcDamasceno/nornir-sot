# The web UI (frontend/), built into the path the Python package serves it from.
FROM node:22-slim AS ui
WORKDIR /ui/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim

RUN apt-get update && apt-get install -y --no-install-recommends openssh-client \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.9.15 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv PATH=/opt/venv/bin:$PATH
WORKDIR /app

# Dependencies first so code edits don't bust this layer
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --extra infrahub --extra web --no-install-project

COPY . .
COPY --from=ui /ui/nornir_sot/web/static nornir_sot/web/static
RUN uv sync --locked --no-dev --extra infrahub --extra web

# config.yaml / settings.yaml / inventory/ are resolved from the working directory
WORKDIR /app/nornir_sot
# The command line by default. For the web UI: --entrypoint nornir-sot-web, or
# `docker compose --profile web up web`.
ENTRYPOINT ["nornir-sot"]
CMD ["--help"]
