# syntax=docker/dockerfile:1.7
# KoshAI API — small, non-root, read-only-friendly image.
FROM python:3.12-slim-bookworm AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /src
COPY apps/api/pyproject.toml ./
COPY apps/api/koshai ./koshai
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --upgrade pip \
 && /opt/venv/bin/pip install ".[redis,otel]"

FROM python:3.12-slim-bookworm AS runtime
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 KOSHAI_ENV=prod \
    KOSHAI_STORAGE_DIR=/var/lib/koshai/objects
RUN groupadd --system --gid 10001 koshai \
 && useradd --system --uid 10001 --gid koshai --home-dir /nonexistent --shell /usr/sbin/nologin koshai \
 && mkdir -p /var/lib/koshai/objects && chown -R koshai:koshai /var/lib/koshai
COPY --from=build /opt/venv /opt/venv
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import os,urllib.request,sys; sys.exit(0 if urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8000\")}/healthz', timeout=2).status == 200 else 1)"]
# One process per container: run the worker with  `python -m koshai.worker`,
# and migrations as a release step with            `python -m koshai.db.migrate`.
# Single-service PaaS hosts can instead run        `python -m koshai.boot`.
CMD ["sh", "-c", "exec uvicorn koshai.main:create_app --factory --host 0.0.0.0 --port \"${PORT:-8000}\" --proxy-headers --no-server-header --no-access-log"]
