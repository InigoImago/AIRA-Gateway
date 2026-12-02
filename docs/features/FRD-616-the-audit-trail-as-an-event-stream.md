# FRD-616 — The audit trail as an event stream

> Phase: 7 · Status: **Built — the record stream of §3 as log lines (FRD-631); a Kafka topic of its own is not built** · Owner: Vadim Scheibe
>
> Origin: asking what it would take to feed a SIEM over OTLP by changing a URL. The transport is a
> configuration change; the **content** is this document.
>
> Related: [`FRD-122`](FRD-122-complete-audit-trail.md) (the audit trail),
> [`FRD-128`](FRD-128-one-post-dispatch-sequence.md) (every request that reached an upstream is
> recorded), [`FRD-204`](FRD-204-config-distribution-kafka.md) (the outbox and the topics),
> [`FRD-505`](FRD-505-requests-and-prompts.md) (payload reads are recorded),
> [`FRD-608`](FRD-608-governance-overview.md) (the register), [`FRD-615`](FRD-615-a-trace-crosses-the-bus.md)
> (what telemetry carries), `ADR-0016`.
>
> **The record stream of §3 is built as log lines ([`FRD-631`](FRD-631-every-event-a-structured-line.md),
> `ADR-0054`):** transport (b), OTLP logs, through the one pipeline every line takes —
> `request_recorded` for every audit row, `payload_read`, `suspension.created` and `.lifted`,
> `anomaly_detected`, and the fourth question's answer, `config.changed` with the configuration
> history behind it ([`FRD-632`](FRD-632-configuration-changes-have-a-history.md)). A SIEM fed with
> logs alone sees every request now, which the owner's test installation — logs to Graylog, no
> traces — did not. Kafka (a) stays unbuilt: a topic on a broker another team operates is an
> infrastructure change. §7's questions 1 and 3 are answered by that: all four records, over OTLP.

**The record stream of §3 is not built as a Kafka topic**: no gateway outbox, no topic. It is built as log lines (above, `FRD-631`).

**Transport (b) is built, and carries spans, not these records.** The delivery channel
([`FRD-618`](FRD-618-any-otlp-consumer.md)) forwards a `traces/siem` pipeline whose filter keeps one
span per request — a span with `aira.use_case` or `aira.outcome` — and the model calls made inside
one ([`FRD-619`](FRD-619-a-model-access-says-who.md)). A request span carries subject, use case,
credential, model, outcome, status, source address, tokens and cost. A request refused **before it
is attributed** writes no audit row, so its span is its only record, marked with `aira.outcome`:
`unauthenticated` for a `401` and for the `429` an address gets after too many failed attempts,
`forbidden` for a use case the credential may not act on — the use case asked for is
`aira.use_case.requested`, never `aira.use_case` — and `unattributed` for a known caller whose
request no use case could be attributed to (none named where one is required, a malformed name, or
on the KIRA surface several to choose from). Each carries the status, the source address and, where
the caller is known, the subject (FRD-122 FR-1). Spans are sampled: `AIRA_OTEL_SAMPLE_RATIO` below 1
thins this channel too, and a caller's `traceparent` flag decides nothing (`FRD-001` FR-7). The
encoding and the Splunk recipe are [`FRD-620`](FRD-620-both-channels-configured-the-same-way.md) and
[`FRD-621`](FRD-621-splunk-hec-as-a-recipe.md). What follows is the content a span does not carry.

## 1. Why the obvious answer does not work

Pointing the OpenTelemetry exporter at a SIEM is one line of collector configuration, and it
delivers the wrong thing. A SIEM asks four questions of a system like this:

| The question | Where the answer is today |
| --- | --- |
| Who called which model, and how did it end? | `request_logs`, in the gateway's Postgres |
| Who read somebody's stored prompt? | `payload_access`, same database |
| Who was stopped, by whom, and why? | `access_suspensions` and `anomaly_events`, same database |
| Who changed access, keys or limits? | Mostly nowhere — see below |

**The fourth answer is a gap, not a pointer.** Only a role change has a history with an author
(`RoleChange`, before and after, `FRD-614`). A row keeps who made it for an API key (`owner`,
`issued_by`), a group grant (`granted_by`), a retired use case (`deleted_by`) and a suspension. A
model approval or price, a budget, a rate limit, a pipeline, an anomaly rule and a use case's
settings keep neither an author nor a history. Management's outbox events carry the new state and no
actor — `api_key.created` names who issued the key, nothing names who revoked it — and are deleted
30 days after delivery.

**Telemetry answers the first question in part, and none of the others.** `FRD-615` established
what actually travels: spans carrying attribution, model, outcome, tokens and cost — good for *"why
is this slow"* and useless for *"who read Frau Müller's prompt on Tuesday"*. Since `FRD-618` the
delivery channel forwards one such span per request, which is a usable *"who called which model,
and how did it end"* — sampled, and not the row.

> **Half of this paragraph has since stopped being true, and the half that changed is the
> interesting one.** It read: *"AIRA's own security lines go to stdout past the standard library,
> so they are not in OTLP either."* That was correct when it was written and `c4e5746` fixed it —
> `forward_to_stdlib` hands every rendered structlog line to the root logger, where the OTLP
> handler is. So `payload_read`, `request_suspended` and `oidc_token_rejected` **do** travel, and a
> SIEM attached today receives them. Verified on 2026-09-02 across the forwarding leg (`FRD-618`).
>
> What has *not* changed is the table above. A log line is not the audit row: it is emitted where
> somebody chose to emit one, in a wording nobody promised to keep, with no schema and no closed
> vocabulary — and there is **no line per served request** at all, because the record of a request
> is a database write. So the four questions still have the answers in the right-hand column, and
> the rest of this document stands. The correction matters anyway: *"a SIEM fed from the collector
> receives a performance feed"* would send a reader looking for a security signal that is in fact
> arriving.

## 2. What already exists, and it is half of this

**Management already publishes a governance event stream.** `usecase.upserted`,
`membership.upserted`, `membership.removed`, `use_case_group.granted` / `.revoked`,
`api_key.created` / `.revoked`, `budget.*`, `ratelimit.*`, `anomaly_rule.*`, `model.*` — written
through a transactional outbox, published to Kafka, at-least-once, ordered per key. A SIEM can
consume those **today**, with no change to Management at all: it is a second consumer group on
topics the gateway already reads. What it receives is the state after each change, not who made it
(§1), on compacted topics that keep only the latest record per key.

That is worth saying first, because it means this feature is not *"build an event stream"*. It is
**"give the data plane the half Management has had since `FRD-204`"** — the acts that happen inside
the gateway, which no other system can see.

## 3. What is missing

Four kinds of record, all in the gateway's database and published nowhere:

- **`request.recorded`** — one per request that reached a model, with the closed `Outcome`
  vocabulary (`served`, `rate_limited`, `budget_exceeded`, `blocked_by_pipeline`, `suspended`,
  `client_gone`, …). This is the volume; everything else is rare.
- **`payload.read`** — who read a stored prompt, which request, on what ground
  (`incident` / `use_case_admin` / `use_case_member`). `ADR-0016` reopened that view *on the
  condition that every read is recorded*; a SIEM is the natural second reader of that record.
- **`access.suspended` / `access.lifted`** — the kill switch, with its author and reason.
- **`anomaly.detected`** — what the detector found, per rule and target.

## 4. Goals and non-goals

**Goals.** One event per act, in a stable schema, at least once, with the closed vocabularies this
system already has. Consumable by a SIEM without AIRA knowing which SIEM.

**Non-goals.**

- **Not a replacement for the audit trail.** The database stays the record; this is a copy for
  somebody else's tooling. If the two disagree, the database is right.
- **No payloads, ever.** Prompts and responses are behind a storage switch, a retention clock and
  a role check. An event stream has none of the three, and a SIEM's retention is measured in years.
  Names of things, never content — the line `audit.tool_summary` already draws.
- **No connector per product.** AIRA emits; a collector, a Kafka connector or the SIEM's own
  ingest translates. Writing a Splunk exporter here is how a project acquires four of them.

## 5. Three transports, and what each costs

**a) A Kafka topic from the gateway.** Symmetrical with `FRD-204` — the same broker, the same
security (`KafkaSecurity`), the same at-least-once semantics, and every SIEM has a Kafka connector.
The gateway would need an **outbox of its own**: it has no producer today, and writing to Kafka
inline on the request path is exactly what `FRD-204` refused.

**b) OTLP logs.** No new infrastructure — the collector is already there and already fans out, so a
SIEM is one exporter. But OTLP/JSON is protobuf-JSON, not an event shape any SIEM parses without a
`transform` processor, and the collector's sending queue is in memory by default: a SIEM outage
loses events unless a file-backed queue is configured. Measured during the round that produced this
document — a dead endpoint produced retries at 24 s, 36 s, 44 s with the spans held in memory.

**c) A pull API with a cursor.** `/v1beta/traces` already pages this way, and a pull model makes
back-pressure the reader's problem rather than ours. It needs an endpoint per record kind, an
authenticated service account, and it makes completeness the *reader's* responsibility — which for
an audit feed is the wrong way round.

**And the shape is now measured rather than described.** A span exported by an AIRA process —
`Content-Type: application/x-protobuf`, which is the only encoding `opentelemetry-python`'s
OTLP/HTTP exporter has — arrives at an endpoint behind `otlphttp/lab` as
`Content-Type: application/json`, gzip-compressed, and decompresses to:

```json
{"resourceSpans":[{"resource":{"attributes":[…,{"key":"service.name","value":{"stringValue":"…"}},
 {"key":"collector","value":{"stringValue":"aira-otel-collector"}}]},
 "scopeSpans":[{"scope":{"name":"…"},"spans":[{"traceId":"6e66…","spanId":"85c8…",
 "name":"…","kind":1,"startTimeUnixNano":"…","endTimeUnixNano":"…",
 "attributes":[{"key":"aira.model","value":{"stringValue":"qwen3:0.6b"}},
 {"key":"aira.outcome","value":{"stringValue":"served"}}],"status":{}}]}]}]}
```

That is the nesting this section warns about, in full: `aira.model` is at
`resourceSpans[].scopeSpans[].spans[].attributes[]` with the key and the value in separate fields,
not `{"aira.model": "qwen3:0.6b"}`. **The conversion is the collector's, not ours** — an
installation that wants a flat event shape puts a `transform` processor in front of the exporter,
and this document's §1 is the list of what those events would have to contain.

(b) can be tried today without touching the reference stack:
`AIRA_OTEL_FORWARD_CONFIG` merges a collector fragment that fans out to your endpoint beside
Grafana (`docs/deployment/dev.md`), in OTLP/JSON or protobuf, with or without a credential, and
`make otlp-inspector` will stand in for the receiver while you look (`FRD-618`). What arrives is
what §1 describes, which is the point of being able to look before building anything.

**Recommendation: (a), with (b) available.** Kafka because the reliability semantics are already
decided and already operated here; OTLP as the low-ceremony option for an installation that has a
collector and modest requirements.

## 6. The hard parts, named

**Completeness is not free, and it is nearly there.** `FRD-128` guarantees that a request reaching
an upstream is recorded however it ended. But `RequestLogWriter` is an async queue, and a full queue
writes **inline** rather than dropping — so the guarantee holds and is paid for in latency under
pressure. An event stream inherits exactly that trade and must not weaken it: dropping an event to
keep the queue short would turn a guarantee into a best effort, silently.

**Retention becomes the SIEM's.** `request_logs` metadata is kept and payloads expire on the use
case's clock; the register (`FRD-608`) states that. Shipping events to a system that keeps them for
seven years changes the answer to *"how long is this kept"* without changing any screen that
answers it. **This is a decision for the owner, not a design detail**, and it is the reason §4 puts
payloads out of scope rather than behind a switch.

**Personal data crosses a boundary.** `subject`, `username`, `source_ip` and the credential prefix
are what make the feed useful and what make it a disclosure. A new recipient is new processing: the
register has to name it.

**Ordering.** Per use case, keyed like the existing topics. Global ordering across use cases is not
offered and should not be implied — a SIEM correlating by timestamp is doing what it does anyway.

## 7. Open questions for the owner

1. **Which records?** All four of §3, or only the acts (payload reads, suspensions, findings) —
   which are rare, high-value, and avoid shipping the full request volume off-box.
2. **Retention**, per §6: is a SIEM allowed to keep what this system deliberately expires?
3. **Kafka or OTLP** — that is really *"does the SIEM team want a topic or an endpoint"*, and they
   should answer it rather than us.
4. Should Management's existing topics be **documented as a SIEM feed** in `INTEGRATIONS.md`? They
   are consumable today and nobody has been told.
