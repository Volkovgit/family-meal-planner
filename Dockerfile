# syntax=docker/dockerfile:1.7
# Сборка зависимостей: uv ставит приложение в /app/.venv, runtime-слой
# получает только готовое окружение и исходники.
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS builder

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

COPY app ./app
# Editable-установка оставляет .pth на /app: config.ROOT, fonts, seed и
# alembic.ini должны указывать на исходники, а не на site-packages.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev

# Caddy — статический бинарник, копируем из официального образа.
FROM caddy:2.10-alpine AS caddy

FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH" \
    MP_CONFIG=/app/deploy/config.docker.toml \
    PORT=8080 \
    HOME=/data \
    XDG_DATA_HOME=/data/caddy/data \
    XDG_CONFIG_HOME=/data/caddy/config

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        fontconfig \
        fonts-dejavu-core \
        libharfbuzz-subset0 \
        libharfbuzz0b \
        libpango-1.0-0 \
        libpangoft2-1.0-0 \
        passwd \
        tini \
        util-linux \
    && rm -rf /var/lib/apt/lists/*

COPY --from=caddy /usr/bin/caddy /usr/bin/caddy
COPY --from=builder /app/.venv /app/.venv

WORKDIR /app
COPY pyproject.toml alembic.ini ./
COPY app ./app
COPY deploy ./deploy
COPY fonts ./fonts
COPY data/seed ./data/seed

RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app --no-create-home --shell /bin/false app \
    && chmod +x /app/deploy/entrypoint.sh \
    && mkdir -p /data /app/gtk \
    && chown -R app:app /app /data

# Entrypoint стартует root только чтобы привести volume к uid 10001,
# затем через setpriv запускает Caddy и uvicorn уже от app.
USER root

EXPOSE 8080
VOLUME ["/data"]

HEALTHCHECK --interval=10s --timeout=5s --start-period=20s --retries=6 \
    CMD-SHELL curl -fsS "http://127.0.0.1:${PORT:-8080}/health" || exit 1

STOPSIGNAL SIGTERM
ENTRYPOINT ["/usr/bin/tini", "--", "/app/deploy/entrypoint.sh"]
