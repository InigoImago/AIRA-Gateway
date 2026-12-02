# Architecture Decision Records (ADRs)

This directory records significant technical/architectural decisions for AIRA Gateway.
Each ADR is immutable once **Accepted** — to change a decision, add a new ADR that supersedes it.

## Convention
- Copy `ADR-TEMPLATE.md`, name it `ADR-NNNN-short-slug.md` (next free number).
- Status: `Proposed` → `Accepted` / `Rejected` / `Superseded by ADR-XXXX`.
- Link every new ADR in the index below.

## Index
| # | Title | Status | Date |
|--:|-------|--------|------|
| 0001 | [Management UI: Angular + Django REST Framework](ADR-0001-management-ui-angular-drf.md) | Accepted | 2026-08-04 |
| 0002 | [Local observability backend: OpenTelemetry Collector + SigNoz](ADR-0002-observability-signoz.md) | Superseded by 0004 | 2026-08-04 |
| 0003 | [Toolchain & runtime versions (Python 3.14 + uv, Node 26)](ADR-0003-toolchain-versions.md) | Accepted | 2026-08-04 |
| 0004 | [Local observability backend: Grafana otel-lgtm](ADR-0004-observability-grafana-otel-lgtm.md) | Accepted | 2026-08-04 |
| 0005 | [Gemini-compatible API surface first (OpenAI later)](ADR-0005-gemini-compatible-api-first.md) | Accepted (OpenAI half withdrawn) | 2026-08-04 |
| 0006 | [API key lifecycle: issued by Management, validated by Gateway (Kafka)](ADR-0006-api-key-lifecycle-split.md) | Accepted | 2026-08-04 |
| 0007 | [Security hardening baseline (authorization boundaries, safe defaults, input bounds)](ADR-0007-security-hardening-baseline.md) | Accepted | 2026-08-04 |
| 0008 | [Redis as the shared counter store for rate limits and budget reservations](ADR-0008-redis-shared-counters.md) | Accepted | 2026-08-05 |
| 0009 | [The gateway learns realm roles, from one shared definition](ADR-0009-gateway-knows-roles.md) | Accepted (amended by 0017, 0025) | 2026-08-06 |
| 0010 | [KIRA parity: bring the contract along, or move the clients?](ADR-0010-kira-parity-and-the-api-contract.md) | Accepted (Option C) | 2026-08-06 |
| 0011 | [Upstreams: platform, dialect, and what a model name means](ADR-0011-upstreams-platform-dialect-identity.md) | Accepted | 2026-08-06 |
| 0012 | [One catalog over many platforms, and what "supports documents" then means](ADR-0012-one-catalog-many-platforms.md) | Accepted | 2026-08-06 |
| 0013 | [The gateway provides auditable model access, not agents](ADR-0013-auditable-model-access-not-agents.md) | Accepted | 2026-08-06 |
| 0014 | [Detection is asynchronous; enforcement is not](ADR-0014-detection-is-asynchronous-enforcement-is-not.md) | Accepted | 2026-08-07 |
| 0015 | [A convenience default is a production default](ADR-0015-a-convenience-default-is-a-production-default.md) | Accepted | 2026-08-08 |
| 0016 | [Stored prompts are readable, and every read is recorded](ADR-0016-content-is-readable-and-every-read-is-recorded.md) | Accepted | 2026-08-09 |
| 0017 | [A role is held through a group, and only through a group](ADR-0017-a-role-is-held-through-a-group.md) | Accepted | 2026-08-09 |
| 0018 | [Everything between the services is a trust boundary](ADR-0018-everything-between-the-services-is-a-trust-boundary.md) | Accepted | 2026-08-09 |
| 0019 | [An allowance belongs to a person, not to a credential](ADR-0019-an-allowance-belongs-to-a-person.md) | Accepted | 2026-08-15 |
| 0020 | [The question catalogue tests a use case's pipeline, not a model](ADR-0020-the-catalogue-tests-a-pipeline.md) | Accepted | 2026-08-16 |
| 0021 | [Three settings we own, and the vendor's own words for the rest](ADR-0021-thinking-levels-are-the-vendors-words.md) | **Accepted** | 2026-08-19 |
| 0022 | [A call to another system says so, on one switch](ADR-0022-a-call-to-another-system-says-so.md) | **Accepted** | 2026-09-01 |
| 0023 | [A comment states the rule; the story lives in the DEVLOG](ADR-0023-a-comment-states-the-rule.md) | **Accepted** | 2026-09-12 |
| 0024 | [The collector has a small core of variables; everything else is a recipe](ADR-0024-the-collector-has-a-core-and-recipes.md) | **Accepted** | 2026-09-13 |
| 0025 | [Keycloak decides who holds a role; AIRA decides what a role may do](ADR-0025-aira-defines-what-a-role-may-do.md) | **Accepted** | 2026-09-13 |
| 0026 | [Speech output is model access, and the audit trail describes its audio](ADR-0026-speech-is-model-access-and-its-audio-is-described.md) | **Accepted** | 2026-09-14 |
| 0027 | [The privacy notice is written from a register the schema is checked against](ADR-0027-the-privacy-notice-is-generated-and-checked.md) | **Accepted** | 2026-09-16 |
| 0028 | [A time bucket is portable, and the database session is UTC](ADR-0028-a-time-bucket-is-portable-and-the-session-is-utc.md) | **Accepted** | 2026-10-01 |
| 0029 | [A release is a Git tag, and the tag is the only place a version lives](ADR-0029-a-release-is-a-git-tag-and-three-images.md) | **Accepted** (trigger superseded by 0030) | 2026-10-07 |
| 0030 | [A release is an annotated tag, and its message is the release notes](ADR-0030-a-release-is-an-annotated-tag-and-its-message.md) | **Accepted** | 2026-10-11 |
| 0031 | [Running a published release is two overlays, not a second stack](ADR-0031-running-a-release-is-two-overlays.md) | **Accepted** | 2026-10-11 |
| 0032 | [Every model access is a chain, and a failed attempt is on the record](ADR-0032-every-model-access-is-a-chain.md) | **Accepted** | 2026-10-11 |
| 0033 | [The budget reaches a developer through code we ship into their client](ADR-0033-a-figure-a-developer-did-not-ask-for.md) | **Accepted** | 2026-10-11 |
| 0034 | [A region outside the list is permitted for a model by name, never for every model](ADR-0034-a-region-permitted-for-a-model-by-name.md) | **Accepted** | 2026-10-13 |
| 0035 | [Windows sign-on is Keycloak's, and AIRA takes no part in it](ADR-0035-windows-sign-on-is-keycloaks.md) | **Accepted** | 2026-10-13 |
| 0036 | [Strict data mode is an installation default, decided on read](ADR-0036-strict-data-mode-is-an-installation-default.md) | **Accepted** | 2026-10-15 |
| 0037 | [Google is reached without a Google key, through the installation's own identity](ADR-0037-google-without-a-google-key.md) | **Accepted** | 2026-10-17 |
| 0038 | [A catalog entry starts from a public model list, and is still decided by a person](ADR-0038-the-catalog-starts-from-a-public-model-list.md) | **Accepted** | 2026-10-17 |
| 0039 | [Reranking is a capability of the core, served on both surfaces](ADR-0039-reranking-is-a-capability-of-the-core.md) | **Accepted** | 2026-10-21 |
| 0041 | [A stream its caller left is read to its end](ADR-0041-a-stream-its-caller-left-is-read-to-its-end.md) | **Accepted** | 2026-10-22 |
| 0043 | [A release is built from pinned code, by jobs that hold only their own token, and signed](ADR-0043-a-release-is-built-from-pinned-code-by-jobs-that-hold-only-their-own-token.md) | **Accepted** | 2026-10-22 |
| 0044 | [A person's own budget replaces the one for everybody, under the use case's](ADR-0044-a-persons-own-budget-replaces-the-one-for-everybody.md) | **Accepted** | 2026-10-25 |
| 0045 | [A model call names its use case, whatever the credential](ADR-0045-a-model-call-names-its-use-case.md) | **Accepted** | 2026-10-25 |
| 0046 | [A stream is never silent for long, and its status waits for a model no longer than that](ADR-0046-a-stream-is-never-silent-for-long.md) | **Accepted** | 2026-10-27 |
| 0047 | [A model's turn state travels with the caller, sealed into a function call's signature](ADR-0047-a-models-turn-state-travels-with-the-caller.md) | **Accepted** | 2026-10-27 |
| 0048 | [A fallback chain per kind of request, the installation's by default](ADR-0048-a-fallback-chain-per-kind-of-request.md) | **Accepted** (decisions 1–2 superseded by 0052) | 2026-10-28 |
| 0049 | [One clock for the installation, set where it is deployed](ADR-0049-one-clock-for-the-installation.md) | **Accepted** | 2026-10-28 |
| 0050 | [The gateway sends the mail, and asks the directory for the address when it sends](ADR-0050-the-gateway-sends-the-mail.md) | **Accepted** | 2026-10-29 |
| 0051 | [A thinking block goes back onto the history it was made on, on every turn](ADR-0051-a-thinking-block-goes-back-onto-its-own-history.md) | **Accepted** | 2026-11-02 |
| 0052 | [A fallback chain belongs to its use case, one per kind of request](ADR-0052-a-fallback-chain-belongs-to-its-use-case.md) | **Accepted** | 2026-11-03 |
| 0053 | [A worker states its own health, in a heartbeat it writes on progress](ADR-0053-a-worker-states-its-own-health.md) | **Accepted** | 2026-11-19 |
| 0054 | [The log line carries the security record, and what a line may say is a register](ADR-0054-the-log-line-carries-the-security-record.md) | **Accepted** | 2026-11-25 |
| 0055 | [Known vulnerabilities are reported by the release and alarmed by the night, not refused](ADR-0055-known-vulnerabilities-are-reported-not-refused.md) | **Accepted** | 2026-11-26 |
| 0056 | [The caller's address is read through the proxies an installation names, not counted](ADR-0056-the-callers-address-is-read-through-proxies-named-by-network.md) | **Accepted** | 2026-11-27 |
| 0057 | [The environment file is loaded by the process, and the environment still decides](ADR-0057-the-environment-file-is-loaded-by-the-process.md) | **Accepted** | 2026-12-01 |
