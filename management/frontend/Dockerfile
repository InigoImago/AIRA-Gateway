# syntax=docker/dockerfile:1.7
#
# Management SPA — build from the repository root, like the other two images:
#   docker build -f management/frontend/Dockerfile -t aira-frontend .
#
# The context is the repo root and not this directory, which is a correction rather than a
# preference. **Docker reads `.dockerignore` only from the context root**, so with this directory
# as the context the repository's own ignore file did not apply — and `COPY . .` then copied a
# developer's 287 MB `node_modules` into the builder *on top of* the tree `npm ci` had just
# installed. Proved with a marker file: the host's copy wins. The build therefore ran against
# whatever happened to be on that machine's disk — a different platform's native binaries for
# esbuild and rollup, a different Node version, or simply something stale — which is a generator
# of "it builds for me" and nothing else. One context root for all three images means one ignore
# file and one rule.
#
# Two stages: the Angular bundle is compiled with Node and then served by nginx, which also
# takes over the /api and /gw proxying that the dev server does in development.
#
# NOTE: the OIDC issuer and client id are **deployment** configuration, not build configuration.
# `deploy/10-runtime-config.envsh` writes `runtime-config.js` at every container start from
# `AIRA_OIDC_ISSUER` and `AIRA_OIDC_CLIENT_ID`, and derives the content policy's `connect-src` from
# the issuer's origin unless `AIRA_CSP_CONNECT_SRC` is set — so a deployment sets two variables and
# never rebuilds this image, and never edits the file, which the next start would overwrite.

# ---- build ---------------------------------------------------------------------------------
FROM node:26-alpine AS builder

WORKDIR /src

# Dependencies first, so a source change does not re-download the world.
COPY management/frontend/package.json management/frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund

# Only this package's own sources. Named explicitly rather than `COPY . .`: with the repo root as
# the context, the latter would drag the whole repository into the image for no reason.
COPY management/frontend/ ./
RUN npm run build

# ---- runtime -------------------------------------------------------------------------------
# **nginx's stable line**, which the image's maintainers rebuild as Alpine ships fixes. A line is
# rebuilt only until the next stable one replaces it, so this tag follows nginx's current stable
# line: check it at every release, because an image whose line has ended keeps building and stops
# being patched.
FROM nginx:1.30-alpine AS runtime

# **Alpine's fixes of the day, not of the base's last rebuild.** The maintainers rebuild on their
# schedule, and a fix Alpine published since — a library's security update — would otherwise wait
# for it. A release builds from nothing, so this takes whatever Alpine's repository holds then.
RUN apk upgrade --no-cache

# `AIRA_CSP_CONNECT_SRC` is deliberately **not** given a value here. The entrypoint derives it
# from `AIRA_OIDC_ISSUER`, and a baked default would win over that derivation silently: a probe
# with the issuer moved to `:8090` still served `connect-src 'self' http://localhost:8080`, because
# `${VAR:-default}` never fires for a variable the image has already set. At the default port the
# wrong value happens to be the right one, which is how this would have shipped.
ENV AIRA_MANAGEMENT_UPSTREAM=http://management:8002 \
    AIRA_GATEWAY_UPSTREAM=http://gateway:8001 \
    AIRA_DNS_RESOLVER=127.0.0.11

COPY --from=builder /src/dist/frontend/browser /usr/share/nginx/html
COPY management/frontend/deploy/default.conf.template /etc/nginx/templates/default.conf.template
# Named `.inc`, not `.conf`, and that is load-bearing. The official image renders every template
# in `templates/` into `/etc/nginx/conf.d/`, and nginx's own configuration ends with
# `include /etc/nginx/conf.d/*.conf` at the **http** level — so a `.conf` here would be loaded
# twice: once http-wide, where it would attach a content policy to the JSON API responses too,
# and once by the `include` in each HTML location. `.inc` is rendered and not auto-loaded.
COPY management/frontend/deploy/aira-headers.inc.template /etc/nginx/templates/aira-headers.inc.template

# Sourced before the templates above are rendered, so the CSP it derives is the one they see.
# `.envsh` because the entrypoint *sources* those and *executes* `.sh` in a subshell, where an
# export dies; `10-` puts it ahead of the image's own `20-envsubst-on-templates.sh`.
COPY management/frontend/deploy/10-runtime-config.envsh /docker-entrypoint.d/10-aira-runtime-config.envsh
# The installation's environment file, when `AIRA_ENV_FILE` names one: its `AIRA_*` variables that
# the container was not started with. `05-` so that the runtime configuration above is written from
# them; executable, because the entrypoint ignores an `.envsh` that is not.
COPY management/frontend/deploy/05-env-file.envsh /docker-entrypoint.d/05-aira-env-file.envsh

EXPOSE 8080

# **What this image is** (`FRD-157`): the release, the commit and the time it was built, handed in
# by the release job (`--build-arg`). nginx states nothing of its own, so here the labels
# `docker inspect` shows say it, as the other two images' do. A build without them says
# `0.0.0+local`, which is true: it is no release. Last, so a new commit rebuilds no layer.
ARG AIRA_BUILD_VERSION=0.0.0+local
ARG AIRA_GIT_COMMIT=
ARG AIRA_BUILD_TIME=
ENV AIRA_BUILD_VERSION=$AIRA_BUILD_VERSION \
    AIRA_GIT_COMMIT=$AIRA_GIT_COMMIT \
    AIRA_BUILD_TIME=$AIRA_BUILD_TIME
LABEL org.opencontainers.image.version=$AIRA_BUILD_VERSION \
      org.opencontainers.image.revision=$AIRA_GIT_COMMIT \
      org.opencontainers.image.created=$AIRA_BUILD_TIME

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=5 \
    CMD wget -qO- http://127.0.0.1:8080/index.html > /dev/null || exit 1
