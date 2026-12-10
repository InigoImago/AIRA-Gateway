"""Gateway-specific settings, on top of :class:`aira_common.config.BaseAiraSettings`.

Every field is an `AIRA_*` environment variable; `docs/CONFIGURATION.md` is the reference for all
of them.
"""

from __future__ import annotations

import sys
from typing import ClassVar, Literal

from pydantic import Field, ValidationInfo, field_validator, model_validator
from sqlalchemy import URL

from aira_common.build import this_build
from aira_common.config import BaseAiraSettings
from aira_common.counters import SentinelConfig, SentinelConfigError, parse_sentinels
from aira_common.forwarded import trusted_proxies
from aira_common.integration_debug import configure_integration_debug
from aira_common.kafka import KafkaSecurity, parse_bootstrap_servers, validate_stage
from aira_common.logging import configure_logging, process_named
from aira_common.logging.lifecycle import configure_identities, say_started
from aira_common.observability import (
    configure_observability,
    exported_signals,
    set_payload_rendering,
)
from aira_common.oidc import (
    DEFAULT_CLOCK_SKEW_SECONDS,
    DEFAULT_EXPIRY_LEEWAY_SECONDS,
    check_tolerance,
)
from aira_common.roles import Role, parse_role_groups
from aira_gateway.residency import parse_model_regions


def _default_jwks_uri(issuer: str) -> str:
    """Keycloak's certificate endpoint for an issuer. One place, because two would drift."""
    return f"{issuer.rstrip('/')}/protocol/openid-connect/certs"


class GatewaySettings(BaseAiraSettings):
    """Configuration for the Gateway API service."""

    credential_plane: ClassVar[str] = "gateway"

    app_name: str = "aira-gateway"

    # Postgres (system of record). Defaults target the local Compose stack from the host.
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "aira_gateway"
    postgres_user: str = "aira"
    postgres_password: str = "aira-local"
    # The gateway's own database user and password, in place of the shared two, for a Vault path
    # both planes read (`FRD-150`). Empty: the shared ones.
    gateway_postgres_user: str = ""
    gateway_postgres_password: str = ""

    # Kafka event bus. Host-facing listener from the Compose stack.
    kafka_bootstrap_servers: str = "localhost:29092"

    # Use an in-memory SQLite DB (set under pytest) instead of Postgres.
    test_database: bool = False

    # Require authentication on the API routes; when False (pure demo) routes are open.
    auth_required: bool = True

    # Require an explicit use case on authenticated requests (FRD-102). Off, a caller in no use
    # case is served outside every budget, limit and release; refused outside local, a demo
    # included (ADR-0015).
    require_use_case: bool = True

    # Extra redaction patterns for stored payloads (`FRD-406`), ';'- or newline-separated regexes.
    # Additive to the built-in credential shapes; an invalid or backtracking pattern stops startup.
    redact_patterns: str = ""

    # Enforce use-case/member usage budgets pre-dispatch (FRD-401).
    enforce_budgets: bool = True
    #: Refuse a model with **no price on file** where a *cost* limit binds the request
    #: (`FRD-610` §3.2).
    #:
    #: An unpriced request contributes nothing to a spend figure — it is counted apart as
    #: `unpriced_requests`, which is right for reporting (unknown is not zero) and means
    #: **unbounded** for enforcement: a use case whose models are all unpriced spends without
    #: limit against a budget that looks configured. Refusing makes a price a precondition for
    #: governance, which is the honest relation between them.
    #:
    #: On by default, with the switch as the escape hatch: an installation with unpriced models and
    #: cost budgets can keep serving while it adds the prices, and it does so **knowing** the limit
    #: is not a limit. A `cost` budget is the only kind affected; token and request limits count
    #: unpriced traffic exactly like any other.
    #:
    #: Named for the family it belongs to rather than for its mechanism: it sits beside
    #: `enforce_budgets`, `enforce_rate_limits` and `enforce_suspensions` in the configuration a
    #: reader scans, and all four answer *what does this installation refuse*. The precision — only
    #: under a cost limit, only a model with no price — is here, in the FRD and in the refusal.
    enforce_priced_models: bool = True
    #: Count a stream the caller left before its vendor reported usage, at the vendor's own free
    #: counting endpoint, and book that floor (`FRD-128` FR-6) — and one that broke off because this
    #: gateway stopped waiting or the connection was lost, while the vendor answered on
    #: (`FRD-408`). Off sends nothing a second time, and such a stream stays unknown — booked as
    #: nothing. On by default: such a stream was billed, and a budget that cannot see it is a
    #: budget an agent client walks through.
    count_cancelled_streams: bool = True
    #: How long a stream whose caller left is read on, for the vendor's own figure of what the
    #: answer cost (`ADR-0041`). Several dialects report usage only in a stream's last chunk, so a
    #: stream closed when its caller left books nothing the vendor said. Read to its end, the answer
    #: is finished — and billed whole, which can cost more than one stopped early — and the booking
    #: is the vendor's own. `0` closes it at once and falls back to the count above.
    drain_left_streams_seconds: float = Field(default=600.0, ge=0, allow_inf_nan=False)
    #: The longest a streamed response stays silent (`ADR-0046`): its status waits this long for a
    #: model's first chunk and then goes out anyway, and a quiet stream sends a keepalive after this
    #: long. A model reading a large context or thinking says nothing for minutes, and a proxy or a
    #: client that sees no byte for its own timeout closes the connection — recorded as a caller who
    #: left. `0` sends nothing: the status waits for the first chunk, as it once did.
    stream_keepalive_seconds: float = Field(default=15.0, ge=0, allow_inf_nan=False)
    #: Anomaly detection (`FRD-501`). Off evaluates nothing; authored rules stay authored.
    detect_anomalies: bool = True
    #: Whether a suspension stops traffic (`FRD-503`). Off records findings and refuses nobody.
    enforce_suspensions: bool = True
    #: How often the detector wakes. A longer interval costs findings latency, not accuracy.
    anomaly_interval_seconds: float = Field(default=60.0, gt=0, allow_inf_nan=False)

    # Mail (`FRD-409`). The relay's host and the sender are shared with Management
    # (`BaseAiraSettings.smtp_host`, `mail_from`); these say how this plane reaches the relay.
    #: The relay's port. 587 is mail submission, 465 TLS from the first byte, 25 a relay that
    #: takes mail from inside the network.
    smtp_port: int = Field(default=587, gt=0, lt=65536)
    #: `starttls` upgrades a plain connection and refuses a relay that cannot, `tls` speaks TLS from
    #: the first byte, and `none` neither — for a relay inside the network that offers no TLS.
    smtp_security: Literal["starttls", "tls", "none"] = "starttls"
    #: A login, where the relay asks for one. Empty sends without.
    smtp_username: str = ""
    smtp_password: str = ""
    #: Where people open the console, so a mail links the tab it is about (`FRD-409` FR-10).
    #: Empty, the mail names the tab instead.
    console_url: str = ""

    # Shared counter store for rate limits and budget reservations (ADR-0008 / FRD-405). Empty
    # makes rate limits per process and budgets racy — documented degradations, not silent ones.
    redis_url: str = "redis://localhost:6379/0"
    #: Redis Sentinel: the sentinels as `host:port,…`. Set, they replace ``redis_url``, and the
    #: client asks them for the leader, which moves to another server on failover.
    redis_sentinels: str = ""
    #: The name the sentinels know the leader by (`sentinel monitor <name> …`).
    redis_sentinel_service: str = ""
    #: The data nodes' ACL user, if they have one, and its password; and the sentinels' own
    #: password where they require one. The passwords are secrets, from Vault.
    redis_username: str = ""
    redis_password: str = ""
    redis_sentinel_password: str = ""
    redis_db: int = 0

    # Enforce per-use-case/per-member request rate limits pre-dispatch (FRD-405). A use case
    # without a configured limit stays unlimited regardless of this toggle.
    enforce_rate_limits: bool = True

    # Failed authentications one source address may make per minute before it must wait. Counts
    # refusals only, so a working credential is never throttled by it. 0 disables it.
    max_auth_failures_per_minute: int = Field(default=60, ge=0)

    # Output tokens assumed for the budget reservation when nothing bounds the answer — no cap from
    # the caller, and neither a default nor a maximum in the model's catalogue entry (FRD-405 §4.2).
    # Reconciled to actual usage; erring high is the safe direction.
    budget_estimate_output_tokens: int = Field(default=1024, ge=0)

    # Requests buffered for the off-path request-log writer (FRD-405 §4.4). A full queue writes
    # inline rather than dropping; 0 writes every record on the request path.
    log_queue_size: int = Field(default=512, ge=0)

    # How this service authenticates to Kafka. `PLAINTEXT` is refused outside `local`: these topics
    # feed the read-model authorization comes from, so an open broker grants admin to anyone.
    kafka_security_protocol: str = "PLAINTEXT"
    kafka_sasl_mechanism: str = ""
    kafka_sasl_username: str = ""
    kafka_sasl_password: str = ""
    # The gateway's own Kafka identity — the consumer's — in place of the shared one (`FRD-150`).
    gateway_kafka_sasl_username: str = ""
    gateway_kafka_sasl_password: str = ""
    kafka_ssl_cafile: str = ""
    #: The stage in every topic name and in the consumer group, on a cluster several stages share
    #: (`aira.t.usecases`). Empty keeps today's names. Management must be given the same one.
    kafka_stage: str = ""

    @field_validator("kafka_stage")
    @classmethod
    def _one_stage(cls, value: str) -> str:
        return validate_stage(value)

    @field_validator("oidc_clock_skew_seconds", "oidc_expiry_leeway_seconds")
    @classmethod
    def _a_tolerance_not_a_lifetime(cls, value: float, info: ValidationInfo) -> float:
        """At startup whether or not OIDC is configured (`FRD-134` FR-3): checked only where a
        verifier is built, a value out of bounds started a plane without a word — until somebody
        switched OIDC on, and it refused to start then."""
        return check_tolerance(value, f"AIRA_{str(info.field_name).upper()}")

    @field_validator("kafka_bootstrap_servers")
    @classmethod
    def _brokers_can_be_dialled(cls, value: str) -> str:
        """At startup: read only by the readiness probe, an undiallable entry was a 500 on every
        probe and never a refusal anybody saw."""
        try:
            parse_bootstrap_servers(value)
        except ValueError as exc:
            raise ValueError(f"AIRA_KAFKA_BOOTSTRAP_SERVERS: {exc}") from exc
        return value

    @field_validator("redis_sentinels")
    @classmethod
    def _sentinel_addresses(cls, value: str) -> str:
        parse_sentinels(value)
        return value.strip()

    def redis_sentinel(self) -> SentinelConfig | None:
        """The Sentinel setup, or ``None`` when the URL is used. Sentinels without the leader's
        name are refused: they could only be asked about a leader nobody named."""
        sentinels = parse_sentinels(self.redis_sentinels)
        if not sentinels:
            return None
        if not self.redis_sentinel_service.strip():
            raise SentinelConfigError(
                "AIRA_REDIS_SENTINELS is set and AIRA_REDIS_SENTINEL_SERVICE is not: name the "
                "leader the sentinels monitor."
            )
        return SentinelConfig(
            sentinels=sentinels,
            service=self.redis_sentinel_service.strip(),
            username=self.redis_username,
            password=self.redis_password,
            sentinel_password=self.redis_sentinel_password,
            db=self.redis_db,
        )

    # The reverse proxies whose ``X-Forwarded-For`` is believed (`FRD-156`, `ADR-0056`): addresses
    # and networks, comma-separated. The header is read from the right while the address that wrote
    # each entry is named here, and the first address that is not is the caller's — the same answer
    # through the console's two proxies and straight to this API through one. Empty, the default,
    # names none: the connection's own address is recorded. Name the proxies, never the callers'
    # networks — a caller inside a named network can choose its address. Management reads the same.
    trusted_proxies: str = ""

    @field_validator("trusted_proxies")
    @classmethod
    def _trusted_proxies_are_addresses(cls, value: str) -> str:
        """An entry that is no address refuses to start, naming it: a typo would otherwise record
        every caller under a proxy's address."""
        trusted_proxies(value)
        return value

    # Hard ceiling on an accepted request body; larger bodies are rejected with 413 before
    # they are buffered (ADR-0007). Sizes, counts and intervals that no request could pass are
    # refused at startup: `-1`, a common way to write "unlimited", made every request a 413, the
    # liveness probe's included.
    max_request_bytes: int = Field(default=8 * 1024 * 1024, gt=0)

    # Attachments one request may carry, and their decoded bytes — per part and in all (FRD-110
    # FR-5). Counted across the whole request, earlier turns included. The bytes sit inside
    # `max_request_bytes`, which base64 inflates by a third: raising them alone turns this
    # refusal into a 413.
    max_attachments: int = Field(default=16, gt=0)
    max_attachment_bytes: int = Field(default=6 * 1024 * 1024, gt=0)

    # Bounds on a caller-supplied response schema (FRD-112 FR-3). It is forwarded, never executed,
    # so these are the gateway's whole exposure to it.
    max_response_schema_bytes: int = Field(default=32 * 1024, gt=0)
    max_response_schema_depth: int = Field(default=8, gt=0)
    max_response_schema_properties: int = Field(default=256, gt=0)

    # Embedding batch bounds (FRD-113 FR-5), chosen with the default rate limits in view: a batch
    # bound above every bucket would make large batches fail permanently.
    max_embedding_batch: int = Field(default=256, gt=0)
    max_embedding_chars: int = Field(default=1_000_000, gt=0)

    # How many records one ranking request may carry (FRD-147 FR-2). Each hundred is a ranking
    # query the provider bills; past this, a request is a corpus rather than a list of candidates.
    rerank_max_records: int = Field(default=200, gt=0)

    # Google AI Studio (FRD-304). Registered only with an API key, and only where `allowed_regions`
    # include `global` — that endpoint names no region and guarantees none.
    google_api_key: str = ""
    #: Which models to offer. Empty by default: the endpoint lists models a new key cannot use, so
    #: ask it instead — the catalog screen's discovery (FRD-507) lists what a key actually serves.
    gemini_models: str = ""
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta"

    #: Where requests may be processed — one list for every cloud (`ADR-0012` §6). Empty falls
    #: back to the EU regions of every supported cloud.
    allowed_regions: str = ""
    #: Regions permitted for **named models alone**, beyond the list: ``region=model,model;…``.
    #: For a model served only where the list does not reach — Agent Platform's open models answer
    #: at `global` alone (`FRD-115` FR-2a) — without permitting that region for every model.
    allowed_model_regions: str = ""

    @model_validator(mode="after")
    def _one_vertex_key(self) -> GatewaySettings:
        """One key in one place: with two, the operator would have to guess which one signs."""
        if self.vertex_credentials and self.vertex_credentials_file:
            raise ValueError(
                "AIRA_VERTEX_CREDENTIALS and AIRA_VERTEX_CREDENTIALS_FILE are both set. Set one: "
                "the key as a value, or the path of a file holding it."
            )
        if self.vertex_metadata_server and (
            self.vertex_credentials or self.vertex_credentials_file
        ):
            raise ValueError(
                "AIRA_VERTEX_METADATA_SERVER is on and Vertex credentials are set as well. Set "
                "one: the machine's own identity, or the credentials."
            )
        return self

    @field_validator("allowed_model_regions")
    @classmethod
    def _model_regions_are_readable(cls, value: str) -> str:
        """At startup: read per request, a typo would refuse the very model it meant to permit."""
        try:
            parse_model_regions(value)
        except ValueError as exc:
            raise ValueError(f"AIRA_ALLOWED_MODEL_REGIONS: {exc}") from exc
        return value

    # Vertex AI / Model Garden (FRD-115). Registered only when a project and credentials are
    # configured; a laptop keeps working on the Generative Language adapter above.
    vertex_project: str = ""
    #: The service-account key, as JSON — from the environment or Vault (`FRD-116`).
    vertex_credentials: str = ""
    #: The same key as a **file** — a Docker or Kubernetes secret, a Vault agent template — read
    #: again whenever it changes, so a rotated key takes effect without a restart (`FRD-141`).
    #: A path, not a credential. Exclusive with the value above.
    vertex_credentials_file: str = ""
    #: Federation's identity, fetched by the gateway as a client of an OIDC provider — Keycloak's
    #: token endpoint, a client id and its secret (`FRD-142`). Used with an `external_account`
    #: configuration above in place of its `credential_source`. The secret from Vault.
    vertex_federation_token_url: str = ""
    vertex_federation_client_id: str = ""
    vertex_federation_client_secret: str = ""
    #: On Google Cloud: the machine's own service account, from the metadata server. No key and no
    #: configuration. Exclusive with the credentials above.
    vertex_metadata_server: bool = False
    #: The Google billing account whose prices the console offers when a model is catalogued
    #: (`FRD-509`), e.g. `012345-567890-ABCDEF`. An identifier, not a secret; the identity above
    #: needs Billing Account Viewer on it. Empty: no billing prices are looked up.
    vertex_billing_account: str = ""
    #: An Agent Platform API key, sent as `x-goog-api-key` instead of a bearer token (`FRD-115`
    #: FR-3a). Same locational hosts, so residency is unaffected. The service account wins if both.
    vertex_api_key: str = ""
    #: ``region/publisher/model`` per entry. The three things the URL and the dialect need.
    vertex_models: str = ""
    vertex_timeout_seconds: float = Field(default=120.0, gt=0, allow_inf_nan=False)
    #: Backstop for Anthropic's required ``max_tokens`` when the catalog declares no default.
    vertex_default_max_tokens: int = 4096
    #: Send a partner model's (Claude's) tools **strict** where the schema allows it — the
    #: provider then guarantees the arguments match (`FRD-143`). Off by default: on Vertex a
    #: strict tool is the
    #: partner-model feature `structured_outputs`, which
    #: `constraints/vertexai.allowedPartnerModelFeatures` forbids unless an administrator allowed
    #: it, and every request carrying a tool would then be refused.
    vertex_partner_strict_tools: bool = False

    # Servers speaking the OpenAI dialect (FRD-123), each configured, priced and audited under its
    # own name so "which machine served this" has an answer:
    #   name=url|models|embedding_models|region, entries separated by ';'
    #   gpu-a=http://gpu-a:11434|qwen3:8b|nomic-embed-text|dc-frankfurt;gpu-b=http://gpu-b:11434|...
    openai_servers: str = ""

    # Single-endpoint shorthand for one entry above, named `ollama`; registered only when a URL is
    # set.
    ollama_url: str = ""
    ollama_models: str = ""
    ollama_embedding_models: str = ""
    #: Recorded on every audit row. Empty makes no residency claim; a name must also appear in
    #: `AIRA_ALLOWED_REGIONS`, or the gateway refuses to start.
    ollama_region: str = ""
    #: Generous: a cold self-deployed model loads for a minute or more (`ADR-0012` §5).
    ollama_timeout_seconds: float = Field(default=300.0, gt=0, allow_inf_nan=False)

    # Cross-origin access (FRD-117 §5.4): an allow-list, empty by default. `*` with credentials
    # refuses to start.
    cors_origins: str = ""
    cors_allow_credentials: bool = False

    # Microsoft Foundry / Azure OpenAI (FRD-120). Registered when the endpoint and a deployment
    # are set; an endpoint without a key refuses to start. Deployment names say nothing reliable
    # about the model, so the mapping is declared (`ADR-0011` rule 2), the region required:
    #   model=deployment|region[|embed], entries separated by ';'
    foundry_endpoint: str = ""
    foundry_api_key: str = ""
    foundry_deployments: str = ""
    #: Pinned rather than "latest", so response shapes never change without a deploy.
    foundry_api_version: str = "2024-10-21"
    foundry_timeout_seconds: float = Field(default=120.0, gt=0, allow_inf_nan=False)

    #: The KIRA surface's stated end date, RFC 8594 (`ADR-0010` Option C). Empty means deprecated
    #: with no date yet; set it the day a migration plan exists.
    kira_sunset: str = ""

    # OIDC bearer validation (Keycloak). When disabled, only API keys are accepted.
    oidc_enabled: bool = False
    oidc_issuer: str = ""
    oidc_audience: str = ""  # empty → skip audience verification (set in enterprise deployments)
    oidc_jwks_uri: str = ""  # empty → derived from the issuer
    #: Several Keycloak issuers at once (`FRD-118` FR-1): ``issuer|audience|jwks_uri`` per entry,
    #: ';'-separated, JWKS optional. Empty means the single pair above. Trusted equally — valid only
    #: while the realms describe one population.
    oidc_issuers: str = ""
    #: How far the issuer's clock may run ahead of ours (`FRD-134`), for `iat` and `nbf`. At 0 a
    #: gateway one second behind refuses every fresh token.
    oidc_clock_skew_seconds: float = DEFAULT_CLOCK_SKEW_SECONDS
    #: How long past `exp` a token is still accepted. Zero: this one extends a credential's life.
    oidc_expiry_leeway_seconds: float = DEFAULT_EXPIRY_LEEWAY_SECONDS

    #: Which Keycloak group confers which AIRA role (`ADR-0017`), as
    #: ``role=/path[,/path];role=/path``. Groups are the only source of a role; empty grants no
    #: oversight to anybody.
    role_groups: str = ""

    def kafka_security(self) -> KafkaSecurity:
        return KafkaSecurity(
            protocol=self.kafka_security_protocol,
            sasl_mechanism=self.kafka_sasl_mechanism,
            sasl_username=self.kafka_sasl_username,
            sasl_password=self.kafka_sasl_password,
            ssl_cafile=self.kafka_ssl_cafile,
        )

    def issuers(self) -> tuple[tuple[str, str, str], ...]:
        """``(issuer, audience, jwks_uri)`` per configured realm, the single pair included.

        One list either way, so nothing downstream has to ask which form was configured.
        """
        if not self.oidc_issuers.strip():
            if not self.oidc_issuer:
                return ()
            return ((self.oidc_issuer, self.oidc_audience, self.jwks_uri()),)
        parsed: list[tuple[str, str, str]] = []
        for entry in self.oidc_issuers.split(";"):
            if not entry.strip():
                continue
            parts = [part.strip() for part in entry.split("|")]
            issuer = parts[0]
            if not issuer:
                raise ValueError(
                    "AIRA_OIDC_ISSUERS has an entry with no issuer. Each is "
                    "'issuer|audience|jwks_uri', and only the last part may be omitted."
                )
            audience = parts[1] if len(parts) > 1 else ""
            jwks = parts[2] if len(parts) > 2 and parts[2] else _default_jwks_uri(issuer)
            parsed.append((issuer, audience, jwks))
        return tuple(parsed)

    def parsed_role_groups(self) -> dict[Role, tuple[str, ...]]:
        """The mapping, parsed once at startup so a malformed value fails loudly and early."""
        return parse_role_groups(self.role_groups)

    def jwks_uri(self) -> str:
        """Return the JWKS URI, deriving it from the issuer when not set explicitly."""
        if self.oidc_jwks_uri:
            return self.oidc_jwks_uri
        return _default_jwks_uri(self.oidc_issuer)

    def uses_sqlite(self) -> bool:
        """Whether this process runs on an in-memory SQLite database rather than Postgres.

        Declared (`AIRA_TEST_DATABASE`), or implied by running under pytest: the hermetic suite
        builds settings in hundreds of places, and one that reached for whatever Postgres the
        machine runs would be a green that depends on the machine. Decided here only, so the
        application and the CLI cannot disagree about which database they are on.
        """
        return self.test_database or "pytest" in sys.modules

    def database_url(self, *, use_sqlite: bool) -> str:
        """Return the async SQLAlchemy URL for the gateway database.

        Built from its parts, never interpolated: a password may hold any character, and a URL is
        split on `@` and percent-decoded — interpolated, `p@ss` named another host and `pa%40ss`
        arrived as `pa@ss`.
        """
        if use_sqlite:
            return "sqlite+aiosqlite:///:memory:"
        return URL.create(
            "postgresql+psycopg",
            username=self.postgres_user,
            password=self.postgres_password,
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        ).render_as_string(hide_password=False)

    @property
    def kafka_brokers(self) -> tuple[tuple[str, int], ...]:
        """Every broker's ``(host, port)``, for the readiness report: the cluster is reachable
        while **any** of them is. Empty when no broker is configured — a single-node install with
        Kafka switched off, which `security.py` accepts."""
        return parse_bootstrap_servers(self.kafka_bootstrap_servers)


def configure_process(settings: GatewaySettings, *, process: str = "api") -> bool:
    """Logging, integration debugging and OpenTelemetry for one gateway process (`FRD-615`).

    The API (`create_app`), every background worker and the migrations call this one function: a
    worker that configured nothing had no tracer provider, so every span it opened was silently
    discarded. ``process`` names which one it is on every line it writes (`FRD-631` FR-3).

    **The export before the first line that matters** (`FRD-631` FR-1): a warning written before
    `configure_observability` reached stdout and never the log store, where an alert could see it.
    So the process says what it is only once its export exists, and the lines written before — Vault
    reads its secrets while the settings are being built — are held for it and handed over then.
    Integration debugging comes before the export because exporters and tokens are watched call
    sites (`FRD-617`). Returns whether telemetry was configured.
    """
    configure_identities(
        strict_data_mode=settings.strict_data_mode,
        pseudonym_secret=settings.pseudonym_secret,
        telemetry_ip=settings.telemetry_ip,
    )
    configure_logging(settings.log_level, json_output=settings.log_json)
    process_named(process)
    configure_integration_debug(settings.debug_integrations)
    set_payload_rendering(settings.debug_otel_payload)
    exported = configure_observability(
        service_name=settings.app_name,
        service_version=this_build().version,
        environment=settings.environment,
        endpoint=settings.otel_endpoint,
        traces_endpoint=settings.otel_traces_endpoint,
        metrics_endpoint=settings.otel_metrics_endpoint,
        logs_endpoint=settings.otel_logs_endpoint,
        enabled=settings.otel_enabled,
        sample_ratio=settings.otel_sample_ratio,
    )
    say_started(
        service=settings.app_name,
        environment=settings.environment,
        signals=exported_signals() if exported else (),
        log_level=settings.log_level,
        trusted_proxies=trusted_proxies(settings.trusted_proxies),
    )
    return exported


#: The name the background workers (config consumer, retention sweep) import it under.
configure_worker = configure_process
