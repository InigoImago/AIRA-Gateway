# FRD-158 — The configuration renders inside the stack

> Phase: 7 · Status: **Built** · Owner: Vadim Scheibe
>
> Origin: an operator's ticket on v0.1.18, priority medium. A CI server deploys AIRA with
> `docker compose` against the Docker daemon of the target host over TLS
> (`DOCKER_HOST=tcp://…:2376`). The `.env` beside the Compose file was produced by the operator's own
> tooling from one YAML per stage, and the operator wants neither: no `.env` in their repository,
> however free of secrets, and no tooling of theirs that re-implements AIRA's naming rules. Nothing of
> theirs is on the host but Vault's secret-id. The owner added one requirement: **a section for
> variables that are written into the file as they are**.
>
> Related: `FRD-116` (Vault, the credentials the file refuses), `FRD-138` (running a published
> release), `FRD-150` (each plane its own credentials), `FRD-153` (one healthcheck per image),
> `FRD-631` (every event a structured line, the field register), `ADR-0007` (fail closed),
> `ADR-0057` (the environment file is loaded by the process).

## 1. Summary

AIRA's configuration contract is the environment (`AIRA_*`, `VAULT_*`), and `tools/config_render.py`
turns an installation's YAML into it — on a developer's machine, into a `.env` that Compose
interpolates. With a remote daemon that `.env` has to exist on the machine running `docker compose`,
so it ends up in the deploying repository or in somebody's tooling.

Now the images carry the renderer. A one-shot service `config` reads the YAML from a variable (or a
file), checks it, writes an **environment file** into a volume and exits; every other service starts
after it and every AIRA process loads that file at its very start, before logging, Vault and the
settings — the environment it was started with winning over the file. The console's nginx does the
same for its `AIRA_*` variables. Compose is left to interpolate two values: the image version and the
YAML.

**What Compose cannot do, measured before this was designed:** it interpolates `${VAR}` before any
container runs, so a file a container writes can never reach `environment:`; that is why the
processes load the file themselves. And it does not apply a changed file on its own — a service whose
definition did not change is not restarted, and runs on the old file until a reboot starts it on the
new one. With `depends_on: {config: {restart: true}}` it is restarted, but Compose stops it *before*
`config` runs, so a configuration that is refused leaves it stopped. A deployment therefore runs
`docker compose run --rm config` first: it checks both planes and writes the file, and only when it
succeeds does `docker compose up` restart what depends on it.

## 2. Goals & Non-Goals

**Goals**
- A deployment needs the installation's YAML and the image version, and no rendered file on the
  machine that runs Compose or on the host.
- A YAML that would not start a plane is refused before anything is stopped, and the previous file
  stays in force.
- One implementation of the rendering rules, used by the image, by `tools/config_render.py` and by
  `make config-check`.
- A section of variables written as they are named, for what is not an AIRA setting: a CA bundle, a
  proxy, an OpenTelemetry SDK variable.
- Every process says in its first line which file it loaded, and the file's SHA-256 — so the log
  shows which configuration a process ran on. No line says a value.
- The `.env` path works as it did.

**Non-Goals**
- **YAML as a settings source in the processes.** `config_render.py` says why the environment stays
  the one contract: a fourth source is a second answer to *where does this value come from*. The file
  is an environment file.
- **Secrets.** They stay in Vault, and the secret-id is a file the host provides.
- **The deployment's own values.** Where the host is, which version runs and the secret-id's path on
  the host are the CI server's business; a section beginning with `x_` holds them in the same file
  and renders nothing.
- **Other containers.** A collector or a proxy beside AIRA does not read the file.
- **A second database name per plane as a setting.** Management's database is still named by the
  deployment (`AIRA_POSTGRES_DB` on its services), as `COMPOSE_DECIDES` records.

## 3. User Stories
- As an **operator deploying from a CI server**, I want to hand the stack one YAML so that nothing
  rendered lives in my repository or on the host.
- As an **operator**, I want a YAML the product would refuse to be refused before my running services
  are touched, with the reason in the log of one container.
- As an **operator**, I want a changed YAML to reach every process on the next deployment, not on the
  next reboot.
- As an **integrator**, I want to set a variable AIRA does not name — `SSL_CERT_FILE`, `HTTPS_PROXY` —
  in the same file.
- As **IT Security**, I want to see in every process's first line which configuration it ran on, and
  to find no configuration value in any line.

## 4. Functional Requirements

- **FR-1 The renderer is in both images.** `aira_common.config` holds the rendering rules that were
  `tools/config_render.py`'s, the list of credentials both planes declare, and the probe of
  `tools/config_check.py` without Vault. PyYAML is a runtime dependency of `aira-common`.
  `python -m aira_common.config render --to <file> [--from <file>] [--check]` and
  `python -m aira_common.config check [--from <file>]`. `tools/config_render.py` and
  `tools/config_check.py` use the same code.
- **FR-2 Where the YAML comes from**, the first that is set and not empty: `--from <file>`,
  `AIRA_CONFIG_YAML_B64` (the file, base64, whitespace ignored), `AIRA_CONFIG_YAML` (the file as
  text). Several set is a warning naming the ignored ones; none is exit 2.
- **FR-3 What renders, and what is refused.** The rules `config_render.py` had — two levels, `core:`
  unprefixed, `vault:` as `VAULT_*`, `secrets:` prose, every other section a prefix, credentials
  refused — and:
  - a section whose name begins with **`x_` renders nothing**, whatever its shape;
  - **`env:` names variables as they are written** (FR-4);
  - refused, naming the key and never the value: a key that is not text, a name that is not a
    variable's (`AIRA_X-DEPLOY_HOST`), one variable produced twice (`core.postgres_host` and
    `postgres.host`), a key the YAML repeats in one mapping, `AIRA_ENV_FILE`,
    `AIRA_CONFIG_YAML` and `AIRA_CONFIG_YAML_B64` (the mechanism, never configuration), and a value
    carrying a password inside a URL (`scheme://user:password@…`);
  - in the image, a YAML that renders no variable at all is refused: an empty file would start every
    service on its defaults.
- **FR-4 The `env:` section.** Each key is a variable's name, written with the case it has; a name
  beginning with `AIRA_` or `VAULT_` in any case must be written in capitals, because those are read
  as settings. Values render as every other value does. Credentials are refused by name as everywhere
  else; a variable that needs a secret and is no setting has no place in this file.
- **FR-5 The check.** With `--check`, and always for `check`, the rendered environment is handed to
  each plane **this image carries** — its settings class and its `unsafe_settings` — in a subprocess
  that holds nothing else and no Vault. A finding the file owns is exit 1 and nothing is written; a
  finding about a credential Vault supplies is reported and not counted. A plane the image does not
  carry is said (`config_plane_not_here`), and its own image's `check` asks it.
- **FR-6 Lines, never values.** Every line is a structured line. `config_rendered` names the
  variables, the SHA-256 of the YAML as read and of the file as written, and whether the file
  changed; a refusal names the key; a YAML that does not parse names the line and column, never the
  text around them; a finding's sentence has every rendered value replaced by its variable's name.
- **FR-7 Written whole or not at all.** Written to a temporary file in the target's directory,
  flushed, mode `0644` — it holds no secret, and the console's nginx reads it as another user — and
  renamed over the target. The text is read back with the loader's own grammar before the rename,
  and must give exactly what was rendered. Whatever fails, the previous file is unchanged.
- **FR-8 Every AIRA process loads the file at its start.** When `AIRA_ENV_FILE` names a file, the
  gateway's and Management's packages load it when they are first imported — before anything reads
  the environment, which covers every process either image runs: both servers, the consumer, the
  retention sweep, the relay, both migrations, the gateway's CLI and any Django command. The
  healthcheck loads it too.
  - **The environment the process was started with wins.** A variable already present — even empty,
    since `AIRA_CORS_ORIGINS=` is an answer — is kept, and its name is listed.
  - The grammar is the one `render` writes. A line that is not `NAME=value`, a name set twice, a file
    that is not UTF-8 or is larger than 1 MiB is refused.
  - `AIRA_ENV_FILE` set and the file missing, unreadable or refused: the process does not start. It
    writes `env_file_unusable` with the path and why, and exits.
  - `process_started` names `env_file`, `env_file_sha256` and `env_file_overridden`.
- **FR-9 The console loads it too.** `05-aira-env-file.envsh` runs before the runtime configuration
  is written and exports each `AIRA_*` variable of the file that is not already in the environment,
  in the same grammar, without evaluating anything. A value holding a line break is not taken, and
  said. A missing or unreadable file stops the container with the path.
- **FR-10 A deployment applies a changed file.** The example composition restarts every service when
  `config` changes (`depends_on: {config: {condition: service_completed_successfully, restart:
  true}}`), and `config` waits for Management's `check` (`config-check`). The documented sequence is
  `docker compose run --rm config`, then `docker compose up`.
- **FR-11 The example and the reader's documents.** `deploy/compose/docker-compose.config-service.yml`
  is an overlay on the applications file and the release overlay; `docs/deployment/integrated.md`
  describes both ways, `docs/CONFIGURATION.md` names `AIRA_ENV_FILE`, `AIRA_CONFIG_YAML(_B64)`, the
  `x_` sections and the `env:` section.

## 5. Design & Architecture

```
CI server                         Docker host (remote daemon)
─────────                         ─────────────────────────────────────────────────────────
config/<stage>.yaml
  │ base64
  ▼
AIRA_CONFIG_YAML_B64 ──compose──▶ config-check (management image)  check            ─┐
AIRA_VERSION                       config       (gateway image)    render --check   ◀┘ completed
                                     │ writes, atomically
                                     ▼
                                   volume aira-config: /run/aira/aira.env  (0644, no secrets)
                                     │ read at start (AIRA_ENV_FILE), the real environment wins
                       ┌─────────────┼───────────────┬──────────────────┬───────────────┐
                       ▼             ▼               ▼                  ▼               ▼
                 gateway-migrate  gateway       gateway-consumer   management(+relay)  frontend
                 management-migrate            gateway-retention  AIRA_POSTGRES_DB    (AIRA_* only)
```

- `aira_common.envfile` — the grammar both halves use (`env_value`, `read_env_value`, `parse`,
  `text`), and the loader (`load`, `load_at_start`, `loaded`). Standard library only, because the
  healthcheck runs it every fifteen seconds and the package root imports nothing.
- `aira_common.config` becomes a package: `settings` (what `aira_common/config.py` was — re-exported,
  so every import keeps working), `credentials`, `installation` (YAML → environment), `check`,
  `cli`, `__main__`.
- `aira_gateway/__init__.py` and `aira_management/__init__.py` call `load_at_start()`. A package's
  `__init__` runs before any of its modules, so no entry point can be added that reads the
  environment first.
- `say_started` reads `envfile.loaded()`.
- Credentials: the image of one plane cannot import the other's settings class, so the list is
  written in `aira_common.config.credentials` and held to both classes by a test, both ways.

## 6. Data Model
None.

## 7. API / Interface Contract

| | |
| --- | --- |
| `AIRA_ENV_FILE` | the environment file a process loads at its start; empty or unset loads none |
| `AIRA_CONFIG_YAML_B64`, `AIRA_CONFIG_YAML` | the installation's YAML, for `python -m aira_common.config` |
| `render --to PATH [--from FILE] [--check]` | exit 0 written, 1 a finding (nothing written), 2 not renderable or not writable (nothing written) |
| `check [--from FILE]` | exit 0, 1 or 2 as above; writes nothing |

The file: comment lines (`# aira-config-source:`, `# aira-config-sha256:`) and `NAME=value` lines,
sorted, each value bare, single-quoted or double-quoted with its escapes spelled out — the grammar
`render` has always written. The same YAML gives the same bytes.

## 8. Security & Privacy
- No secret reaches the file (FR-3, FR-4): it is readable by every container that mounts it and its
  variables' names are logged.
- No value reaches a line (FR-6).
- The console takes `AIRA_*` names only, so the file cannot set an nginx entrypoint switch or a
  variable an nginx template would substitute by accident.
- The file cannot change what an image says it is: `AIRA_BUILD_*` and `AIRA_HEALTH_PORT` are in the
  image's environment, which wins.
- Nothing processed about a person changes, so the privacy notice does not (`ADR-0027`).

## 9. Observability
`config_rendered`, `config_checked`, `config_refused`, `config_finding`, `config_finding_for_vault`,
`config_plane_not_here`, `config_sources_ignored`; `env_file_unusable`; three fields on
`process_started`. New fields: `config_source`, `config_sha256`, `env_file`, `env_file_sha256`,
`env_file_changed`, `env_file_overridden`, `variables`, `settings`.

## 10. Testing & Acceptance Criteria

**Acceptance (the ticket's):**
1. A valid YAML: `config` exits 0, every service becomes healthy, nothing is maintained by hand on
   the host but the secret-id — FR-1, FR-7, FR-8, FR-10.
2. `postgres.password: x`: `config` exits ≠ 0 pointing at Vault, no other service is recreated, the
   previous file is unchanged — FR-3, FR-7, FR-10.
3. A `!` finding of `--check` (`environment: production`, `kafka.security_protocol: PLAINTEXT`):
   as 2 — FR-5.
4. `AIRA_ENV_FILE` names a missing file: gateway, Management and the workers do not start and name
   the path — FR-8.
5. `AIRA_POSTGRES_DB: aira_mgmt` on Management's services wins over `postgres.db` — FR-8.
6. The console serves `runtime-config.js` with the YAML's issuer, `AIRA_OIDC_ISSUER` not in the
   Compose file — FR-9.
7. A restarted host: the services come back on the file in the volume without `config` running —
   FR-7 (`restart: "no"` on `config`).
8. Every `process_started` names `env_file` and its SHA-256; no line of `config` says a value —
   FR-6, FR-8.
9. The `.env` path works unchanged — `AIRA_ENV_FILE` unset loads nothing.

## 11. Dependencies & Risks
- `restart: true` on `depends_on` needs Compose 2.17 or later.
- A deployment that runs `docker compose up` without the `run` first and with a YAML that is refused
  stops the services that depend on `config`, and leaves them stopped until the YAML is fixed — loud,
  and the reason the documented sequence has two steps.
- A YAML larger than about 95 KiB does not fit into one environment variable once base64-encoded
  (Linux limits one to 128 KiB); `--from` with a mounted file has no such limit.

## 12. As built (2026-12-01)

Built as specified. Measured on the three images built from this tree, against a throwaway stack of
the infrastructure file's Postgres, Kafka and Redis beside another running stack, with the release
overlay pointing at the local images and the YAML of an installation in `local`:

- `docker compose run --rm config`: `config-check` accepted, `config` asked the gateway, said
  `config_plane_not_here` for Management and rendered 18 variables — the `x_deploy` section nothing,
  the `env:` names as written — into the fresh volume, as `aira`.
- `up --wait`: both migrations exited 0 and the six services became healthy. Every `process_started`
  named `/run/aira/aira.env` and the digest `config_rendered` stated; Management's three named
  `AIRA_POSTGRES_DB` as kept, and migrated into `aira_mgmt` (30 tables; the gateway's 19).
- The console served `runtime-config.js` with the YAML's issuer and client, and the content policy's
  `connect-src` derived from it, with no `AIRA_OIDC_ISSUER` in its environment.
- `postgres.password` was refused by `config-check` (exit 2), production with `PLAINTEXT` Kafka by
  five of Management's findings (exit 1); after both, the same containers with the same start times
  and the file with the same digest. No line of either said a value: the plaintext JWKS address read
  `<AIRA_OIDC_JWKS_URI>`.
- A changed YAML (the currency) recreated `config` and restarted every service on the new digest;
  a `docker exec` of the gateway's image read the new currency through the package's `__init__`.
- Restarting every long-running container brought each back healthy on the file; `config` did not
  run again.
- `AIRA_ENV_FILE` naming a missing file: the gateway's server, Management's migration and the
  console refused to start, naming the path.

**Not verified here:** Compose against a remote daemon — the overlay mounts no file of the checkout
and the gate ran against the local daemon; and a run with Vault, which these processes read as they
always have, after the file.
