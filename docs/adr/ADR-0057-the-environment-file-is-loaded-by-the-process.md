# ADR-0057 — The environment file is loaded by the process, and the environment still decides

- **Status:** Accepted
- **Date:** 2026-12-01
- **Deciders:** Vadim Scheibe (owner, by an operator's ticket), with Claude
- **Related:** `FRD-158`, `FRD-116` (Vault above the environment), `ADR-0007` (fail closed)

## Context

An installation is configured by one YAML, which `tools/config_render.py` turns into a `.env` that
Compose interpolates. A deployment that runs `docker compose` against a remote Docker daemon from a
CI server has to keep that `.env` on the CI server — in its repository, or rendered by tooling of its
own that re-implements AIRA's naming rules. The operator wanted neither, and nothing of theirs on the
host but Vault's secret-id.

A container can render the YAML inside the stack. But Compose interpolates `${VAR}` in its file
before any container runs, so a file one container writes can never become another container's
`environment:`. Something inside each process has to read it.

## Options considered

- **YAML as a fourth settings source**, read by the settings classes. A second answer to "where does
  this value come from", read at a different moment on each plane — the reason the renderer exists
  instead (`config_render.py`'s own docstring). And it reaches only settings: `VAULT_*` is read from
  `os.environ` before any settings object exists, and `SSL_CERT_FILE`, a proxy or an OpenTelemetry
  SDK variable are read by libraries, never by a settings class.
- **The settings classes' `.env` source pointed at the file.** Same reach as above, in python-dotenv's
  grammar, which is not the one the renderer writes.
- **An entrypoint that loads the file and `exec`s the command.** One place, any language — and
  bypassed by everything that does not start through the entrypoint: Docker's `HEALTHCHECK`, and
  `docker exec … python -m aira_gateway.cli`, the break-glass key, which would run unconfigured.
- **The process loads it, into `os.environ`, before anything reads it** — chosen. The gateway's and
  Management's package `__init__` call one loader (`aira_common.envfile`); a package's `__init__`
  runs before any of its modules, so every entry point of both images, and any added later, loads it
  first. The healthcheck calls it explicitly.

## Decision

1. **The file is the environment.** Loaded into `os.environ`, it is read by everything that reads the
   environment, unchanged. Vault still ranks above it, as above any environment variable.
2. **The environment the process was started with wins**, a variable present but empty included —
   `AIRA_CORS_ORIGINS=` is an answer. A service names its own value over the file's (Management's
   database); an image's statement of what it is (`AIRA_BUILD_VERSION`) cannot be overridden by a
   file. The names it kept are stated in `process_started`.
3. **One grammar**, the one `render` writes and Compose reads (`aira_common.envfile`); the console's
   nginx reads it with an awk program held to the Python reader by a test.
4. **Fail closed.** `AIRA_ENV_FILE` set and the file missing, unreadable, larger than 1 MiB, not UTF-8
   or not one `render` writes: the process writes `env_file_unusable` and does not start, and applies
   nothing of a refused file. Unset or empty loads nothing — the `.env` way is unchanged.
5. **The file holds no secret.** Its mode is `0644`, so containers running as other users read it,
   and the renderer refuses credentials by name and passwords inside URLs.

## Consequences

- Positive: a deployment needs the YAML and the image version, and every process states the SHA-256
  of the configuration it ran on — the same digest `config` wrote it with.
- Positive: a variable that is no setting has a place in the YAML (`env:`), which a settings source
  would not have given it.
- Negative: an import of `aira_gateway` or `aira_management` has a side effect. It is a no-op without
  `AIRA_ENV_FILE`, and the test suite removes that variable before the first import.
- Negative: Compose does not restart a service whose definition did not change, and stops one with
  `restart: true` on its dependency before that dependency runs again. A deployment therefore runs
  the `config` service on its own first (`docker compose run --rm config`), then `up`.
- Follow-up: per-plane database names as settings (`AIRA_<PLANE>_POSTGRES_DB`, as `FRD-150` did for
  credentials) would let the YAML say what the deployment says today.
