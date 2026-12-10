# syntax=docker/dockerfile:1

# Comments are provided throughout this file to help you get started.
# If you need more help, visit the Dockerfile reference guide at
# https://docs.docker.com/go/dockerfile-reference/

# Want to help us make this template better? Share your feedback here: https://forms.gle/ybq9Krt8jtBL3iCk7

ARG PYTHON_VERSION=3.12.3
ARG NODE_VERSION=24

# The web site (web/) is built here and only its finished files go into the image.
FROM node:${NODE_VERSION}-slim AS site
WORKDIR /site
COPY web/package.json web/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci
COPY web/ ./
# The calendar page builds the event artwork in (web/src/pages/Calendar.tsx reads
# ../../../images/events, which is /images/events here).
COPY images/events/ /images/events/
RUN npm run build

FROM python:${PYTHON_VERSION}-slim AS base

# Pin uv so image builds are reproducible (bump deliberately).
COPY --from=ghcr.io/astral-sh/uv:0.11.19 /uv /uvx /bin/

# Prevents Python from writing pyc files.
ENV PYTHONDONTWRITEBYTECODE=1

# Keeps Python from buffering stdout and stderr to avoid situations where
# the application crashes without emitting any logs due to buffering.
ENV PYTHONUNBUFFERED=1
ENV UV_COMPILE_BYTECODE=1
ENV UV_LINK_MODE=copy
ENV UV_PROJECT_ENVIRONMENT=/opt/venv
ENV PATH="/opt/venv/bin:$PATH"

WORKDIR /app

# Create a non-privileged user that the app will run under.
# See https://docs.docker.com/go/dockerfile-user-best-practices/
ARG UID=10001
RUN adduser \
    --disabled-password \
    --gecos "" \
    --home "/nonexistent" \
    --shell "/sbin/nologin" \
    --no-create-home \
    --uid "${UID}" \
    appuser

# Install dependencies as a separate step to take advantage of Docker's caching.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    uv sync --frozen --no-dev --no-install-project

# Copy the source code into the container.
COPY . .
COPY --from=site /site/dist ./web/dist

# Create the logs and pictures directories and set permissions before switching user (a new
# named volume takes the owner of the directory it is mounted on).
RUN mkdir -p /app/logs /app/pictures && chown -R appuser:appuser /app/logs /app/pictures

# Switch to the non-privileged user to run the application.
USER appuser

# The bot handles SIGTERM itself (graceful shutdown: stop background jobs, persist
# gift-code progress, close the DB pool). Run migrations with the one-off
# `migrate` service in compose.yaml or `alembic upgrade head` before starting.
STOPSIGNAL SIGTERM

# Run the bot. The web service in compose.yaml starts the API from the same image.
CMD ["python", "main.py"]
