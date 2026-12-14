# AlgoT engine image. Base images are pinned by digest (Dependabot bumps them).
# python:3.12-slim-bookworm, digest checked 12 Dec 2026. Stay on 3.12 (see pyproject.toml).
FROM python:3.15-slim-bookworm@sha256:703fe652e2a2e47adbeaad9e7513221004a80f013c7c2e01a5ddccf2854c43cc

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

RUN useradd --system --uid 10001 algot
USER algot

# Secrets arrive as ALGOT_* environment variables at run time, never in the image.
ENTRYPOINT ["/app/.venv/bin/algot"]
CMD ["engine", "--env", "paper"]
