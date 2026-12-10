# Pointing a Gemini-compatible client at AIRA

For anybody with a framework, SDK or tool that already speaks Google's Generative Language API and
wants it to go through AIRA instead of straight to Google.

Responses are shown as the gateway words them, shortened with `…`. Where something is *not*
verified, it says so rather than implying it.

> The short version: the client changes its **base URL** — to one that names its use case,
> `https://<gateway>/uc/<use-case>/v1beta` — and its **API key**, and nothing else. What has to
> happen first is administration — every request must belong to a **use case**, and somebody must
> have released the models it may call.

Related reading: [`deployment/`](deployment/README.md) to get a stack running,
[`MIGRATION-KIRA.md`](MIGRATION-KIRA.md) for the predecessor's own wire contract,
[`REQUEST-LIFECYCLE.md`](REQUEST-LIFECYCLE.md) for what happens to a request on the way through.

---

## 1. The surface

Mounted at **`/v1beta`** and at **`/v1`**, Google's two versions of the API, with Google's
colon-verb convention — behind `/uc/<use-case>`, which a model call carries whatever its
credential (§3). Google's JavaScript and Go SDKs call `/v1` unless told otherwise, its Python and
Java SDKs `/v1beta`; either works, and `/v1beta` is what the examples below set explicitly:

| | |
|---|---|
| `POST /v1beta/models/{model}:generateContent` | one answer |
| `POST /v1beta/models/{model}:streamGenerateContent?alt=sse` | SSE, as the SDK expects |
| `POST /v1beta/models/{model}:embedContent` · `:batchEmbedContents` | vectors |
| `POST /v1beta/models/{model}:countTokens` | the model vendor's own count of a request, free |
| `GET /v1beta/models` · `GET /v1beta/models/{model}` | the catalog |
| `GET /v1/models` · `GET /v1/models/{model}` · `POST /v1/models/{model}:generateContent` · `:streamGenerateContent` · `:embedContent` · `:batchEmbedContents` · `:countTokens` | the same routes at `/v1` |
| `GET /v1beta/me/budget` | not Google's: what the calling credential is allowed, and what is left of it |
| `POST /v1/projects/{project}/locations/{location}/rankingConfigs/{config}:rank` | Google's ranking API: records ordered against a query and scored |

Any other verb is answered `400` *"Unknown method"*.

**`:countTokens`** takes `contents`, or a whole `generateContentRequest` — one of the two — and
answers `{"totalTokens": n}`: what the model's vendor counts a generation of that request as, its
system instruction and functions included, from the vendor's own endpoint, which it does not
charge for. It passes what a generation passes before anything leaves — the use case, the rate
limit at one request, the use case's pipeline (a redactor sees the text before the vendor does),
the model's release and region — and leaves a row in the audit trail that books no token and
nothing against a budget. Only the model asked for is counted, never a fallback, and a model whose
vendor counts nothing for this gateway (Claude, an OpenAI-compatible server) is refused by name
rather than estimated. A model's `supportedGenerationMethods` names `countTokens` where it can be
counted.

**Ranking** is served on Google's own path, so Google's ranking client is pointed at the gateway by
its endpoint, with an API key or token of the gateway as its credential — and names the use case
as any client does, with `/uc/<use-case>` in front of the path or the `X-AIRA-Use-Case` header
(§3). `model` is required and names a catalogue entry declared a reranker; the project, location
and configuration in the path select nothing — the gateway ranks in its own Google project, at the
locations the catalogue gives the model, for the use case the request belongs to. A ranking weighs
one request per hundred records against the use case's rate limit and budget; where the use case's
pipeline reads each text, it weighs one per text against the rate limit.

The credential goes in `x-goog-api-key`, `?key=` or a bearer header — whichever your client already
uses. Errors keep Google's envelope, `{"error": {"code": …, "message": …, "status": …}}`, so a
client that parses `error.status` keeps working.

A model name may contain a colon (`qwen3:0.6b`); the verb is split at the **last** one, so
self-hosted names work unchanged.

---

## 2. Set-up, once per client

Identical to the KIRA path — [`MIGRATION-KIRA.md` §2](MIGRATION-KIRA.md#2-what-has-to-be-set-up-first)
has each call with its response, and how a script gets `$TOKEN`. In short:

```bash
# 1. what the installation has approved at all
curl -s http://localhost:8002/api/v1/models/ -H "authorization: Bearer $TOKEN"

# 2. the use case
curl -X POST http://localhost:8002/api/v1/use-cases/ -H "authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d '{"slug":"assistant","name":"Coding assistant"}'

# 3. the models it may call — empty means none
curl -X PATCH http://localhost:8002/api/v1/use-cases/assistant/ -H "authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d '{"allowed_models":["qwen3:0.6b"]}'

# 4. who may use it — a person, or a Keycloak group
curl -X POST http://localhost:8002/api/v1/use-cases/assistant/members/ -H "authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' -d '{"username":"ucuser","role":"user"}'
curl -X POST http://localhost:8002/api/v1/use-cases/assistant/groups/ -H "authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' -d '{"group_path":"/aira/assistants","role":"user"}'

# 5. the key — shown once
curl -X POST http://localhost:8002/api/v1/use-cases/assistant/api-keys/ -H "authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' -d '{"label":"opencode","owner":"ucuser"}'
```

The key expires after 30 days unless `expires_in_days` asks otherwise, and after 180 at most. The
use case and the key reach the gateway on the outbox relay's next run; until the use case has
arrived, a model call is answered `403` *"Use case 'assistant' is not known to this gateway"*.

Two switches are **off by default** and matter to assistants — turn them on for this use case if
you need them:

```bash
curl -X PATCH http://localhost:8002/api/v1/use-cases/assistant/ -H "authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d '{"tools_enabled": true, "prompt_caching_enabled": true}'
```

`tools_enabled` carries function declarations through to the model (AIRA never executes one —
the call comes back to your client). Without it, `tools` is refused by name, which is what an
assistant hits first. The model must also declare tool calling in the catalogue; one that does not
is skipped by a fallback chain.

---

## 3. The use case — in the base URL

**Every model call names its use case, whatever the credential** — an API key as much as a
Keycloak token. A key is issued for one use case and may name only that one; a person names one of
those their grants reach. Either puts the use case in front of the path, which is the only thing a
client that takes a base URL needs to change — or sends a header, where a client can set one and
not its path:

```
POST /uc/assistant/v1beta/models/…        base URL https://<gateway>/uc/assistant/v1beta
X-AIRA-Use-Case: assistant                with the base URL https://<gateway>/v1beta
```

The gateway strips the prefix before routing, so everything after it is the URL Google's clients
already build. Where both appear the header wins. A model call that names none is refused, and the
refusal says what to add — for a key, its own use case:

```
400  {"error": {"code": 400,
      "message": "Missing use case: every model call names one, with the /uc/<use-case> path prefix
                  or the X-AIRA-Use-Case header. This key belongs to 'assistant': put /uc/assistant
                  in front of the path.",
      "status": "INVALID_ARGUMENT",
      "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo",
                   "reason": "INVALID_REQUEST", "domain": "aira.gateway", …}]}}
```

The KIRA surface applies the same rule ([`MIGRATION-KIRA.md`
§3.3](MIGRATION-KIRA.md#33-the-use-case--in-the-base-url)). Reading the catalog (`GET`) or what
is left of a budget spends nothing and names no use case; a key's reading is its own use case's.

**Neither spelling grants access.** Naming a use case you are not in is a 403, not a shortcut, and
so is a key naming a use case other than its own.

---

## 4. Verified clients

**A runnable program for each of the clients below** — Google's SDKs in Python, Java, JavaScript
and Go, LangChain, LlamaIndex, LangChain4j, Spring AI, the AI SDK, the PHP client, RubyLLM,
`gemini-rust`, plain HTTP in Python and C#, and curl — is in [`examples/`](../examples/README.md),
each with every credential its client can carry.

### `google-genai` (the official Python SDK)

Generation, SSE streaming, embedding, the error envelope with the reason and the request id, an
attached image, and turning thinking off — all unmodified; a stream kept alive while the model is
quiet, read by the synchronous and the asynchronous client alike, and one that breaks off raised as
an error; a function call's signature handed back by a chat; and the JSON Schema fields
(`parameters_json_schema`, `response_json_schema`) and `thinking_level`.
`gateway/tests/test_google_sdk_speaks_to_us.py` runs twelve cases from this SDK against the gateway
on a real socket in AIRA's own test suite, and `gateway/tests/test_real_gemini_clients.py` three
more, so the compatibility is asserted by the client rather than by us.

```python
from google import genai
from google.genai import types

client = genai.Client(
    api_key="aira_a69e58c1_68d4…",
    # The SDK adds `/v1beta` itself, so its base is the use case's address without it.
    http_options=types.HttpOptions(
        base_url="http://localhost:8001/uc/assistant", api_version="v1beta"
    ),
)

response = client.models.generate_content(
    model="qwen3:0.6b",
    contents="Say OK.",
    config=types.GenerateContentConfig(
        max_output_tokens=24,
        thinking_config=types.ThinkingConfig(thinking_budget=0),
    ),
)
print(response.text, response.usage_metadata.total_token_count)
```

### The AI SDK's Google provider (`@ai-sdk/google`), every major

What most TypeScript agents — OpenCode among them — are built on, and it has changed what it sends:
its first major declares tools in Google's OpenAPI subset and sends a single tool as an object
rather than a list; its fourth declares every tool in JSON Schema (`parametersJsonSchema`), asks for
structured output in JSON Schema (`responseJsonSchema`) and sets Gemini 3's `thinkingLevel`. All
four majors — with the `ai` release each ships for — run a two-step tool call, a structured answer
and a stream against the gateway in its own test suite (`tools/clients`, `make test-clients`), and
the test records which form each one sent.

**A function call's `thoughtSignature` goes back unchanged**, on the call it came with. A thinking
model validates it on the turn that continues the call, and on a Claude model it carries the
model's own thinking for the turn: a call handed back without it continues without the model's
reasoning so far. The second, third and fourth majors hand it back, as do Google's SDK and both
OpenCode generations; the first major drops it.

### OpenCode, both generations

Two products under one name, and they send different requests: **OpenCode 1** (npm `opencode-ai`)
talks to Gemini through the AI SDK's Google provider above; **OpenCode 2** (npm `@opencode/cli`) is a
rewrite with a Gemini client of its own, which streams with `streamGenerateContent?alt=sse` and
declares every tool in JSON Schema (`parametersJsonSchema`). Both are run against the gateway in its
own test suite (`make test-clients`): a coding turn with a real tool call and its answer, and the
terminal interface with the budget plugin, read back from the screen. OpenCode 2 is run with its own
configuration and with OpenCode 1's, the shape the console hands out, which it still reads.

Two places write the configuration, with the key in it — so treat the file as the credential it is:

- the console's **API keys** tab, beside a key it has just issued: **Copy OpenCode config** and
  **Download opencode.json**, and **Download budget plugin**;
- `make showcase`, or `make showcase-agent` alone, which writes `opencode.showcase.json` for the
  showcase's `coding-assistant` use case.

Both list only the models released to the use case that declare tool calling. The shape, which both
generations read:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "provider": {
    "aira": {
      "npm": "@ai-sdk/google",
      "name": "AIRA Gateway",
      "options": {
        "baseURL": "http://localhost:8001/uc/assistant/v1beta",
        "apiKey": "aira_…"
      },
      "models": {
        "qwen3:0.6b": { "name": "qwen3:0.6b via AIRA", "limit": { … }, "cost": { … } }
      }
    }
  },
  "model": "aira/qwen3:0.6b"
}
```

The console's file gives each model, where the catalogue has the figures, its `limit` — the context
window and output cap — and its `cost`: input, output, cache-read and cache-write prices per million
tokens (a cache price the catalogue leaves out written as the gateway charges it), plus the rates
above 200 000 prompt tokens where the catalogue prices a long prompt from that length. OpenCode
draws its context gauge and adds up a session's cost from these, and counts a rate it is not given
as free. The prices are the installation's, unconverted; OpenCode prints every cost with `$`, so
where the installation does not count in US dollars its currency is in the model's name
(`qwen3:0.6b via AIRA (EUR)`).

OpenCode 2's own shape for the same provider, with the key taken from the environment or from its
credential store:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "providers": {
    "aira": {
      "name": "AIRA",
      "env": ["AIRA_API_KEY"],
      "package": "@opencode/ai/providers/google",
      "settings": { "baseURL": "https://<host>/gw/uc/<use-case>/v1beta" },
      "models": { "gemini-3.5-flash": { "capabilities": { "tools": true } } }
    }
  },
  "model": "aira/gemini-3.5-flash"
}
```

**The budget in the session.** The budget plugin adds an *AIRA budget* section to OpenCode's session
sidebar — the limit that will refuse first, as a bar and a sentence, then what you spent today, this
week and this month — and a `/budget` dialog with every allowance. One file serves both generations:
save it as `.opencode/plugins/aira-budget/tui.tsx` (or under `~/.config/opencode/plugins/aira-budget/`
for every project). OpenCode 2 finds it there; OpenCode 1, from 1.4, also needs `.opencode/tui.json`
with `{"plugin": ["./plugins/aira-budget/tui.tsx"]}`. It uses the key OpenCode already sends to the
gateway and stores none. For many workstations, every release from v0.1.7 on carries the file as
`opencode-aira-budget-<version>.tar.gz` with its checksum. Unpack it into `~/.config/opencode`; for
OpenCode 1, add the same entry to `~/.config/opencode/tui.json`. The archive brings no `tui.json`
of its own, so a developer's settings are never overwritten. [`tools/opencode/`](../tools/opencode/README.md) has the plugin and the
hand-editable configuration the first measurement was made with.

**The model's thinking.** The console's file gives each model the thinking settings its catalogue
entry declares, as OpenCode *variants*: `none`, the level words from `minimal` to `high`, and
`auto`, least thinking first — OpenCode 1 sends the first one with its own small requests, such as
a session's title. Choose one with `ctrl+t`, or on the command line with `--variant high`
(OpenCode 1) or `--model aira/<model>#high` (OpenCode 2); `opencode run --thinking` prints the
reasoning. With none chosen, a model whose catalogue entry has a thinking default returns its
reasoning as well: the default names what the model does when nothing is asked, so it costs nothing
more, and the model reference proposes it wherever the vendor documents it. The reasoning comes
back where the request asks for it and the use case returns it, so the file asks — on each model,
and in each variant that thinks — wherever the use case returns reasoning, and nowhere else. A file
downloaded before reasoning was turned off asks for what is then refused: download it again. On a
use case that returns none, OpenCode 2 is refused once a variant is chosen, because it then asks
for the reasoning itself. What shows is what the vendor
sends: Gemini a summary of its thinking — Gemini 3.5 Flash for some steps only, and at `low` often
none — GLM its thinking whole, and OpenAI's reasoning models on Azure nothing.

A file handed out before the variants existed has none; add them per model by hand, naming only
words the model's catalogue entry declares — any other word is refused by name, and OpenCode's
Google client cannot send Claude's `xhigh` or `max` at all:

```json
"models": {
  "gemini-3.5-flash": {
    "name": "gemini-3.5-flash via AIRA",
    "variants": {
      "low": { "thinkingConfig": { "thinkingLevel": "low" } },
      "high": { "thinkingConfig": { "thinkingLevel": "high" } }
    }
  }
}
```

Three things that make OpenCode fail against a Gemini endpoint and are not the gateway's:

- **No OpenAI options on this provider.** `extraBody`, `store`, `drop_params` and similar are
  OpenAI-provider settings; written into a Gemini request body, a field Google's API does not have
  is refused — here as at Google.
- **The key outside the file**: OpenCode 1 keeps it with `opencode auth login --provider aira`
  (`~/.local/share/opencode/auth.json`), OpenCode 2 with `opencode auth login aira`, which asks for
  it. Then `apiKey` can be left out of the configuration. Do not pass the key on OpenCode 2's command
  line (`--answer`): it writes its command line into its log.
- **The use case in the base URL**, which every model call needs: `baseURL`
  `https://<host>/gw/uc/<use-case>/v1beta` through the console's proxy, or
  `https://<gateway>/uc/<use-case>/v1beta` directly — the console's file carries it already. A
  configuration rolled out before every call had to name its use case lacks it, and every turn is
  answered `400` until it is added.

### Every other language and framework

Each client below was run against the gateway — generation, a stream, a function call, a
structured answer, embeddings single and batched, speech where the client has a word for it,
ranking where it is a ranking client — with the key in the client's own setting, a Keycloak token
in the same setting, a token as `Authorization: Bearer`, a client-credentials token, and the use
case by path and by header. The configuration shown is the one that was run. `<gateway>` is the
gateway's address and `<use-case>` the use case's slug.

| Language | Client | Pointed at AIRA by |
| --- | --- | --- |
| Python | `google-genai` (also through LlamaIndex, PydanticAI, Haystack, Google ADK) | `HttpOptions(base_url="https://<gateway>/uc/<use-case>", api_version="v1beta")` |
| Python | any framework built on `google-genai` without a base-URL setting (Haystack) | `GOOGLE_GEMINI_BASE_URL=https://<gateway>/uc/<use-case>` and `GEMINI_API_KEY` |
| Python | `google-generativeai` (deprecated) | `configure(api_key=…, transport="rest", client_options={"api_endpoint": "https://<gateway>/uc/<use-case>"})` |
| Python | LangChain `langchain-google-genai` | `ChatGoogleGenerativeAI(model=…, google_api_key=…, base_url="https://<gateway>/uc/<use-case>")`, the same for `GoogleGenerativeAIEmbeddings`; headers in `additional_headers` |
| Python | LiteLLM (and what runs on it) | `completion(model="gemini/<model>", api_key=…, api_base="https://<gateway>/uc/<use-case>/v1beta")`; headers in `extra_headers` |
| Python | PydanticAI | `GoogleProvider(api_key=…, base_url="https://<gateway>/uc/<use-case>")` |
| Python | Google ADK | `Gemini(model=…, base_url="https://<gateway>/uc/<use-case>")`, the key in `GOOGLE_API_KEY` |
| Java | `com.google.genai` (also under Spring AI) | `Client.builder().apiKey(…).httpOptions(HttpOptions.builder().baseUrl("https://<gateway>/uc/<use-case>").apiVersion("v1beta").build())`; Spring AI's chat and embedding models take that `Client` (`genAiClient(…)`) |
| Java | LangChain4j `langchain4j-google-ai-gemini` | `GoogleAiGeminiChatModel.builder().apiKey(…).baseUrl("https://<gateway>/uc/<use-case>/v1beta")`; headers in `customHeaders` |
| Go | `google.golang.org/genai` | `HTTPOptions: genai.HTTPOptions{BaseURL: "https://<gateway>/uc/<use-case>"}` with `Backend: genai.BackendGeminiAPI` |
| Go | `github.com/google/generative-ai-go` (deprecated) | `option.WithEndpoint("https://<gateway>/uc/<use-case>")`, `option.WithAPIKey(…)` |
| Go | LangChainGo `llms/googleai` | `googleai.WithAPIKey(…)`, the endpoint as an option of the underlying client (`option.WithEndpoint`), and `googleai.WithHarmThreshold(googleai.HarmBlockUnspecified)` — see below |
| JavaScript | `@google/genai` | `httpOptions: { baseUrl: "https://<gateway>/uc/<use-case>" }` |
| JavaScript | `@google/generative-ai` (deprecated), and LangChain.js on it | `getGenerativeModel({ model }, { baseUrl: "https://<gateway>/uc/<use-case>" })`; LangChain.js `new ChatGoogleGenerativeAI({ model, apiKey, baseUrl })` |
| JavaScript | Genkit `@genkit-ai/google-genai` | `googleAI({ apiKey, baseUrl: "https://<gateway>/uc/<use-case>", apiVersion: "v1beta" })` |
| JavaScript | Gemini CLI | `GOOGLE_GEMINI_BASE_URL=https://<gateway>/uc/<use-case>`, `GEMINI_API_KEY`, the API-key sign-in |
| PHP | `google-gemini-php/client` | `Gemini::factory()->withApiKey(…)->withBaseUrl('https://<gateway>/uc/<use-case>/v1beta/')`; headers with `withHttpHeader` |
| Ruby | `ruby_llm` | `gemini_api_key`, `gemini_api_base = "https://<gateway>/uc/<use-case>/v1beta"` |
| Rust | `gemini-rust` | `GeminiBuilder::new(key).with_base_url("https://<gateway>/uc/<use-case>/v1beta/")` — with the final `/` |
| Rust | `genai` | a `ServiceTargetResolver` whose endpoint is `https://<gateway>/uc/<use-case>/v1beta/` |

**Google's ranking client** is pointed at the gateway by its endpoint and REST transport, in every
language: Python `RankServiceClient(transport="rest", client_options=ClientOptions(api_endpoint="https://<gateway>/uc/<use-case>", api_key=…))`,
Java `RankServiceSettings.newHttpJsonBuilder().setEndpoint("https://<gateway>/uc/<use-case>").setApiKey(…)`,
Go `discoveryengine.NewRankRESTClient(ctx, option.WithEndpoint("https://<gateway>/uc/<use-case>"), option.WithAPIKey(…))`.
The Node client takes a host and a port and no path: it names the use case in the
`X-AIRA-Use-Case` header (`otherArgs.headers`). A token goes where a key would, or as the
client's credentials (`google.oauth2.credentials.Credentials(token=…)` in Python, a fixed
`AccessToken` in Java, an `oauth2.StaticTokenSource` in Go).

**A Keycloak token is read wherever a key is** — `x-goog-api-key`, `?key=` or a bearer header —
so a client whose only credential setting is its key can carry a person's or a service account's
token there. A token expires (Keycloak's default is minutes, not days), so a long-running
application refreshes it; one that cannot is better served by a key.

What the clients themselves get wrong, measured:

- **gRPC is not served.** The deprecated Python SDK uses gRPC unless told `transport="rest"`, and
  so do Google's Vertex SDKs; the gateway speaks REST alone.
- **Vertex mode is not served.** A client in Vertex mode — `google-genai` with `vertexai=True`,
  Spring AI's and LangChain4j's Vertex modules, the Vertex SDK — builds Vertex AI's paths
  (`…/projects/{project}/locations/{location}/publishers/…`). The gateway answers them `404` saying
  so; configure the client for the Gemini API instead, as above.
- **LiteLLM** (1.80) sends no credential at all on an embedding when `api_base` is set — neither
  its `api_key` nor `extra_headers` — so its embeddings cannot reach the gateway; and its speech
  call ignores `api_base` and goes to Google with the key it was given, a gateway key included.
- **LangChainGo** sends a safety threshold for every category on every call: carried to a Gemini
  model, and refused by a model of another vendor (§5); with its threshold "unspecified" it sends
  none. It has no endpoint option of its own.
- **LangChain4j's embedding model** and the Gemini CLI have no header setting: name the use case in
  the path.
- **In Go's deprecated SDK**, `option.WithHTTPClient` replaces the transport that adds the key.
- **The `gemini-ai` Ruby gem** has no base-URL setting.
- **The PHP client's** model listing fails on a catalogue entry without declared limits.
- **Genkit** sends the speech model `gemini-2.5-flash-tts` to Google's Interactions API
  (`/v1beta/interactions`), which the gateway does not serve; through `generateContent` the same
  model speaks.
- **Semantic Kernel's Google AI connector** in Python (1.36) cannot be pointed anywhere: it runs
  Google's deprecated SDK over gRPC with no endpoint setting, and sent its key to Google.
- **C#** was not run: Google's .NET SDK, `Mscc.GenerativeAI` and Semantic Kernel's .NET connector
  are unmeasured.

**A thinking model's reasoning comes back only when the request asks for it**
(`includeThoughts: true`), as Google answers (§5) — as `thought: true` parts before the answer.
Google's current SDKs, LlamaIndex, LiteLLM, PydanticAI, Haystack, Spring AI, Genkit, the AI SDK,
LangChain.js, `ruby_llm`, the Rust `genai` crate and the Gemini CLI keep such parts apart. The
deprecated SDKs in Python, JavaScript and Go, LangChain4j, `gemini-rust`, the PHP client and a
hand-written integration that reads `parts[0].text` would show the reasoning as the answer, or fail
on it, and LangChain in Python returns the answer as a list of blocks: with these, do not ask for
it.

If a client of yours is not listed, the fastest check is `GET /v1beta/models` with your key: a
`200` means the credential is accepted, and lists what this gateway serves. It checks only that the
credential may name the use case in the base URL, not that the gateway holds it yet — a model call
does: a `400` *"Missing use case"* means the base URL lacks `/uc/<use-case>`, and a `403` saying
the use case is *not known to this gateway* means its configuration has not arrived yet. Anything
after that is the client's own configuration.

---

## 5. What AIRA carries, refuses, and why

**Both of Google's ways to write a schema are carried.** The OpenAPI subset (`parameters`,
`responseSchema`) is parsed into AIRA's own vocabulary and refused outside it; JSON Schema
(`parametersJsonSchema`, `responseJsonSchema`) is carried **as written** to whichever model answers
— Gemini, Claude and OpenAI-dialect servers all take JSON Schema natively — and a schema a provider
cannot take comes back as its 400, with its reason. Both are bounded alike: 32 KiB, eight levels,
256 properties. `thinkingLevel` (`low`, `high`, …) is the model's own level word and must be one the
catalogue declares for the model. `tools` may be a list or a single tool object.

**Every spelling Google reads is read here.** Google's API is protobuf behind proto3's JSON
mapping, and clients use each spelling it allows, so each is the same request: a field by its
camelCase name or its proto name in snake_case (`function_declarations`, `response_mime_type`); an
enum by its name or its number (`"type": 6` for an object, `"taskType": 1`, `"mode": 2`); a field at
its default — `null`, `[]`, `""`, `false`, `0`, `…_UNSPECIFIED` — as a field not sent; one object
where a list is expected (`"contents": {…}`, `"parts": {…}`) as a list of one; and the model's name
in the body, where it names the model of the URL. A refusal names the field as Google documents it,
and every bound below counts every spelling.

**What a function returns** — `response` in Google's subset or `responseJsonSchema` in JSON Schema,
which Google's SDKs fill from a typed function's return type whenever they run its calls themselves
— is carried to a Gemini model; Claude and the OpenAI dialect have no word for it, and are passed
over by name. **A document's `title`** on an embedding is carried to Google's embedding models —
read first by the use case's pipeline, like the text it titles — and an OpenAI-dialect model is
passed over by name.

**How much one request may hold.** At most 128 function declarations across its tools — Google's
own maximum for a request to Gemini — 10 000 turns in `contents` and 20 000 parts across them, and a
body of at most 250 000 JSON values nesting at most 64 levels — the last two counted before the body
is decoded, the others before the request is validated — each refused with a `400` naming it: what
a body costs is its structure, and every bit of it is paid before a rate limit can refuse anything.
An inline attachment or a long text is one value, however long, so the bound is never about size —
a large tool result that would break it travels as text. Size has its own bound: a body larger than
`AIRA_MAX_REQUEST_BYTES` (8 MiB by default) is refused `413`, unread, naming the limit.

**Functions, as current clients write them.**

- A parameter may be a union without a `type` (`{"anyOf": [{"type": "string"}, {"type": "null"}]}`)
  and may be `type: null`: that is how JSON Schema generators write an optional argument.
- `toolConfig` takes Google's four modes — `AUTO`, `ANY` (a call is required), `NONE` (no call) and
  `VALIDATED` — and `allowedFunctionNames` with `ANY` or `VALIDATED`. A model whose provider cannot
  say the mode is skipped by name. Claude and the OpenAI dialect have no `VALIDATED`, and Claude
  refuses `ANY` with a thinking budget.
- A function's result may carry media in `functionResponse.parts` (an image a tool looked at, a PDF
  it read). It is checked like any attachment and goes to a model that reads it there: Gemini, or
  Claude. The OpenAI dialect's tool messages take text only, so such a model is skipped.
- A call and its result are paired by `id` where both carry one; without an id they are paired by
  name, as Google pairs them.
- Function calling is the use case's to switch on, and the switch covers the conversation as well
  as the declarations: where it is off, a request carrying a `functionCall` or a `functionResponse`
  is refused `400 FAILED_PRECONDITION` even when it declares nothing. A function's result reaches
  the model unread by any checking step, so a use case that has not enabled functions receives
  none.
- `usageMetadata.cachedContentTokenCount` reports what a provider's prompt cache served.

Google's API rejects unknown fields and so does this one. A field accepted and dropped answers with
a **200** and is wrong in a way nobody can see: a dropped `stopSequences` leaves the output
unbounded, a dropped `seed` gives a different answer every call, and a dropped `safetySettings`
applies a governance control nowhere.

So there are three answers, and never a silent one:

* **carried** — portable across the models AIRA serves;
* **refused by name, with the reason** — out of scope by design:
  * `cachedContent` — provider-side state;
  * Google's own tools — `googleSearch`, `codeExecution`, `urlContext`, `googleSearchRetrieval`,
    `computerUse`, `fileSearch`, `googleMaps` — which run at Google, even as an empty object, since
    its presence is what switches the tool on; and a function declared `NON_BLOCKING`, a behaviour of
    the Live API;
  * parts as `fileData`, `executableCode` or `codeExecutionResult` — attachments go inline, and code
    execution is not offered;
  * `responseLogprobs`, `logprobs`, `mediaResolution`, `enableEnhancedCivicAnswers`;
  * a `candidateCount` other than 1;
  * a `responseMimeType` other than `text/plain`, or `application/json` without a `responseSchema`
    or `responseJsonSchema`;
  * a declaration made twice — a function with both `parameters` and `parametersJsonSchema`, an
    answer with both `responseSchema` and `responseJsonSchema`, a `thinkingLevel` beside a
    `thinkingBudget` — which Google refuses as well;
  * a `responseModalities` other than text, or speech alone — it would return prose where images
    were asked for;
  * a `thinkingConfig` at the top level rather than inside `generationConfig`;
* **the candidate is skipped** — the model or its dialect has no word for it, so a fallback chain
  moves on rather than answering with less than was asked for. `safetySettings` is one: Google's
  five Gemini categories and five thresholds, by name or by number, reach a Gemini model as sent,
  and a Claude or OpenAI-compatible model is passed over by name — or refuses the request where
  nothing is behind it. An entry naming no threshold, or "unspecified", asks for the model's default
  and is left out, so `safetySettings: []`, which LangChain and Google's deprecated JavaScript SDK
  send on every call, reaches every model. A category Gemini does not filter, or a threshold Google
  does not name, is refused naming what is accepted.

Three that surprise people:

* **`includeThoughts`** is the question, and the use case the answer. With `true`, a thinking
  model's reasoning comes back, buffered or streamed, as `thought: true` parts before the answer,
  and is stored with it; with `false`, or nothing, none comes back — as Google answers, so a client
  that does not know `thought` parts is never shown it as the answer (§4). `true` where the use
  case has turned reasoning off is refused by name, rather than answered without the thoughts. On a
  Claude model of the budget generation (4.5 and earlier), a function call is continued with the
  caller's own thinking budget only where the request asks for the reasoning: the model's thinking
  block travels with the call, and it is the reasoning.
* **speech is carried.** `responseModalities: ["AUDIO"]` with a `speechConfig` returns one
  `inlineData` part of audio from a model the catalogue declares as speaking, buffered or streamed.
  The audit trail keeps the audio's description and hash, not the audio.
* **an incapable model is skipped, never sent a stripped request.** If a chain's next candidate
  cannot read the PDF you attached, it is passed over — and if none qualifies the request fails.
  A dropped attachment produces no error, it produces a confident wrong answer with a 200.

**Attachments** go inline, as `inlineData` with a `mimeType` and base64 `data`. Fifteen media types
are accepted — `application/pdf`, `application/x-javascript`, `text/javascript`, `text/plain`,
`text/html`, `text/md`, `text/csv`, `text/xml`, `text/rtf`, `image/png`, `image/jpg`, `image/jpeg`,
`image/webp`, `image/heic`, `image/heif` — by default at most 16 parts and 6 MiB of them in all, counted
across the whole conversation a request carries; an installation can raise both. A PDF or an
image must carry its format's signature bytes; the text types have none to check. A model reads only
the types its catalogue entry declares.

**When something did not work**, AIRA says what in Google's own terms and in headers, so no SDK
parses anything new:

* a refusal's `error.details` holds one `google.rpc.ErrorInfo` whose `reason` names the control —
  `BLOCKED_BY_PIPELINE` with `metadata.step`, `BUDGET_EXCEEDED` with `metadata.resets_at`,
  `RATE_LIMITED`, `NO_CAPABLE_MODEL`, `UPSTREAM_ERROR`, … — and `metadata.request_id`. The
  `google-genai` SDK keeps `details` on its `APIError` and prints it, so the reason and the id are in
  the line a developer reads;
* every response carries `X-AIRA-Request-Id`; an answer carries `X-AIRA-Model`, the model that
  actually answered; wherever the use case's pipeline ran, a block included, `X-AIRA-Pipeline` says
  what it did (`pii_filter=redacted`, `model_route=a>b`, …); a refusal carries `X-AIRA-Reason`; an
  answer from a model the catalogue marks deprecated carries
  `Warning: 299 - "Model … is deprecated and will be withdrawn."`;
* the message says who acted: the provider by its name (`Google Vertex AI returned 529. Reason:
  overloaded_error.`), or AIRA where the gateway stopped (`AIRA stopped waiting: …`, a `504`).

**A stream is never silent for long.** A model reading a large context or thinking says nothing for
minutes, and a proxy between you and AIRA closes a connection that carries nothing. So the status
of `streamGenerateContent` waits at most 15 seconds for the first chunk, and a quiet stream sends a
blank line every 15 seconds — which SSE dispatches nothing for, and which is whitespace inside the
JSON array. The `google-genai` SDK, every version, the AI SDK's Google provider in every major and
both OpenCode generations read such a stream; so does `@google/genai`, Google's JavaScript SDK,
**from 1.21.0** (September 2025) — an older one stops at the first blank line with *Incomplete JSON
segment at the end*. If every model of the chain fails after the status went out, the stream ends
with Google's error object, which the SDKs raise as an error. `AIRA_STREAM_KEEPALIVE_SECONDS=0`
turns this off for an installation whose clients cannot take it.

With strict data mode on — the default — the use case's own people cannot read prompts and answers.
Paste the request id into **Use case → Requests → Request id**: the request's details say, step by
step, what the pipeline decided, which models were tried and why each did not answer, and the
message the caller was given.

---

## 6. Checking it worked

* **Use case → Requests** — every request, which model, how it ended, what it cost, which functions
  it asked for
* **Use case → Overview**, the **Consumption** card — tokens and spend, whether or not a budget is
  set
* **Reporting** — across use cases, with a CSV export

A request refused once it is attributed to the use case is recorded too: the log says what was
*asked*, not only what was served. One refused before that — a rejected key, a use case the caller
is not in or did not name — leaves no audit row; its trace span is its record.
