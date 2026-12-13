# syntax=docker/dockerfile:1.7
# TaskForge AI — Production Backend Image (Python 3.11, ARM64/AMD64 compatible)
# Single-instance, single-worker FastAPI + LangGraph in-process runtime.

FROM python:3.11-slim-bookworm AS builder

COPY --from=ghcr.io/astral-sh/uv:0.9.1 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0

WORKDIR /app

# Install locked production dependencies only (--no-dev excludes pgserver,
# which has no Linux aarch64 wheel and is dev/test-only).
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY app ./app
COPY migrations ./migrations
COPY alembic.ini ./alembic.ini
RUN uv sync --frozen --no-dev

FROM python:3.11-slim-bookworm AS runtime

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

RUN groupadd --system --gid 10001 taskforge \
    && useradd --system --uid 10001 --gid taskforge --home-dir /app --shell /sbin/nologin taskforge

COPY --from=builder --chown=taskforge:taskforge /app/.venv /app/.venv
COPY --from=builder --chown=taskforge:taskforge /app/app /app/app
COPY --from=builder --chown=taskforge:taskforge /app/migrations /app/migrations
COPY --from=builder --chown=taskforge:taskforge /app/alembic.ini /app/alembic.ini

USER taskforge

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=25s --retries=5 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=4)"]

# Single-instance, single-worker Uvicorn with FastAPI lifespan enabled (never --lifespan off).
# Proxy headers are governed exclusively by TrustedProxyHeadersMiddleware (--no-proxy-headers).
# Graceful shutdown window (40s) accommodates TASKFORGE_SHUTDOWN_TIMEOUT_SECONDS=30 + SSE drain.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-proxy-headers", "--timeout-graceful-shutdown", "40"]
