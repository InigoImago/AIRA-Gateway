# syntax=docker/dockerfile:1.7
#
# Gateway API (data plane) — build from the repository root:
#   docker build -f gateway/Dockerfile -t aira-gateway .
#
# The build context is the repo root because the gateway is a member of a uv workspace and
# shares `aira_common` with the management backend; the lockfile lives at the root and covers
# all members.
#
# The same image runs every gateway process — the HTTP service (default command), the Kafka config
# consumer (`python -m aira_gateway.consumer.worker`) and the retention sweep
# (`python -m aira_gateway.retention --loop`) — because they share a codebase and configuration.
# Migrations run from here too (`alembic upgrade head`).

# ---- build ---------------------------------------------------------------------------------
FROM python:3.14-slim-trixie AS builder

# **The installer is pinned to one release and to its digest.** It reads the lock and writes every
# package into the image, so a tag that can be moved is a way to change what ships — and a moving
# tag builds with whichever installer a machine happened to pull last. Raised by hand, in both
# Python images at once (`tools/tests/test_every_image_a_build_starts_from_is_pinned.py`).
COPY --from=ghcr.io/astral-sh/uv:0.12.24@sha256:3af4716e991d6956a41e573eab705d0ee08500cd829ed30293eb8472f372c65a /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# Dependency metadata first: this layer only rebuilds when a dependency actually changes, not on
# every source edit.
COPY pyproject.toml uv.lock ./
COPY libs/pyproject.toml libs/
COPY gateway/pyproject.toml gateway/
COPY management/backend/pyproject.toml management/backend/
# `sharing=locked`: **a cache mount is shared by default**, and compose builds this image once per
# service that names it — four, since every service running a second process out of it now declares
# its build. Four `uv sync` processes writing one cache directory at the same time race, and the
# failure is a bare "process did not complete successfully" on a machine whose cache is cold enough
# for there to be real writing to race over. Locked serialises them; the wait is a few seconds and
# only on a cold cache.
RUN --mount=type=cache,target=/root/.cache/uv,sharing=locked \
    uv sync --frozen --no-dev --no-install-workspace --package aira-gateway

COPY libs/ libs/
COPY gateway/ gateway/

# --no-editable installs the workspace packages into the venv itself, so the runtime image does
# not need the source tree on disk.
RUN --mount=type=cache,target=/root/.cache/uv,sharing=locked \
    uv sync --frozen --no-dev --no-editable --package aira-gateway

# ---- runtime -------------------------------------------------------------------------------
FROM python:3.14-slim-trixie AS runtime

# **Debian's security fixes of the day, not of the base's last rebuild.** The image's maintainers
# rebuild on their schedule, and a fix Debian has published since — OpenSSL's, for one — would
# otherwise wait for them. A release builds without a layer cache, so this takes whatever Debian's
# repositories hold that day. `update` in the same step: without fresh lists `upgrade` has nothing
# to install and still succeeds.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade --yes --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --system --gid 10001 aira \
    && useradd --system --uid 10001 --gid aira --home /app --no-create-home aira \
    && install -d -o aira -g aira -m 0755 /run/aira

WORKDIR /app

COPY --from=builder --chown=aira:aira /app/.venv /app/.venv
# Alembic's migration scripts are data, not part of the installed package.
COPY --from=builder --chown=aira:aira /app/gateway/alembic.ini /app/gateway/alembic.ini
COPY --from=builder --chown=aira:aira /app/gateway/migrations /app/gateway/migrations

# `AIRA_HEALTH_PORT`: where the healthcheck asks a process that keeps no heartbeat — the API's own
# `/healthz`.
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    AIRA_HEALTH_PORT=8001

# `/run/aira`, created above as `aira`'s: where a deployment's one-shot `config` service writes the
# environment file every process loads (`FRD-158`). A named volume mounted there starts as a copy of
# the directory, owner included, so a service running as `aira` can write into a volume Docker
# created as root.
USER aira
EXPOSE 8001

# **What this image is** (`FRD-157`): the release, the commit and the time it was built, handed in
# by the release job (`--build-arg`). Every process states them in its first line, on every span and
# metric and on `/healthz`; `docker inspect` shows them as the image's labels. A build without them
# says `0.0.0+local`, which is true: it is no release. Last, so a new commit rebuilds no layer.
ARG AIRA_BUILD_VERSION=0.0.0+local
ARG AIRA_GIT_COMMIT=
ARG AIRA_BUILD_TIME=
ENV AIRA_BUILD_VERSION=$AIRA_BUILD_VERSION \
    AIRA_GIT_COMMIT=$AIRA_GIT_COMMIT \
    AIRA_BUILD_TIME=$AIRA_BUILD_TIME
LABEL org.opencontainers.image.version=$AIRA_BUILD_VERSION \
      org.opencontainers.image.revision=$AIRA_GIT_COMMIT \
      org.opencontainers.image.created=$AIRA_BUILD_TIME

# **One check for every process this image runs.** A worker writes a heartbeat when it makes
# progress, and the check judges it by the age the worker wrote into it; the API keeps none, and the
# check asks its `/healthz`. It prints why, which `docker inspect` keeps. The start period covers a
# worker's first progress — the consumer's broker accepting it, the first sweep finishing.
HEALTHCHECK --interval=15s --timeout=5s --start-period=60s --retries=5 \
    CMD ["python", "-m", "aira_common.healthcheck"]

# A stopping container waits this long for running requests, then cancels the ones still running —
# most streams, since a model's answer usually takes longer — and the application's shutdown cuts
# short the streams still read after their callers left. It then waits at most three seconds more
# for each of those to book what it used and hand over its row before it closes the writer, the
# counters and the vendors' clients: five and three, inside Docker's own ten seconds before it
# kills the process.
CMD ["uvicorn", "aira_gateway.main:app", "--host", "0.0.0.0", "--port", "8001", "--timeout-graceful-shutdown", "5"]
