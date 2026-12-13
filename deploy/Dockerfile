# AlgoT engine image. Base images are pinned by digest (Dependabot bumps them).
# python:3.12-slim-bookworm, digest checked 12 Dec 2026. Stay on 3.12 (see pyproject.toml).
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv

ENV UV_FROZEN=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --no-dev --no-install-project
COPY src ./src
COPY config ./config
COPY migrations ./migrations
COPY alembic.ini ./
RUN uv sync --no-dev

# Mount points the jobs write to, owned by algot so a fresh volume inherits the owner:
# /app/var/data for market data (settings: market_data.data_dir) and /app/var/kite for the
# day's Kite token file (ADR-0020). Both are git-ignored and docker-ignored.
RUN useradd --system --uid 10001 algot \
    && install -d -o algot -g algot -m 0750 /app/var/data \
    && install -d -o algot -g algot -m 0700 /app/var/kite \
    && install -d -o algot -g algot -m 0750 /app/var/logs
USER algot

# Secrets arrive as ALGOT_* environment variables at run time, never in the image.
ENTRYPOINT ["/app/.venv/bin/algot"]
CMD ["engine", "--env", "paper"]
