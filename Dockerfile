# syntax=docker/dockerfile:1

FROM python:3.13-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH"
WORKDIR /app

# Installs the locked runtime dependencies into /opt/venv; fails if uv.lock is outdated.
FROM base AS builder
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev

# Tooling image for tests, lint and formatting. Compose bind-mounts the source code.
FROM builder AS dev
RUN uv sync --locked

# Application image: runtime dependencies only, without uv, running as a non-root user.
FROM base AS runtime
RUN useradd --system --no-create-home app
COPY --from=builder /opt/venv /opt/venv
# Application source only; .dockerignore also keeps the tests out of the build context.
COPY src/ src/
# The original challenge files: bootstrap imports them unless DATASET_DIR says otherwise.
COPY 02_banco_sangre/ 02_banco_sangre/
USER app
EXPOSE 8000
# --chdir src puts the source directory on the import path, as running src/manage.py does.
# The control socket (new in Gunicorn 27) is unused; the app user has no home directory for it.
CMD ["gunicorn", "--chdir", "src", "config.wsgi:application", "--bind", "0.0.0.0:8000", \
     "--workers", "2", "--no-control-socket"]
