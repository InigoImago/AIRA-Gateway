"""The pre-dispatch sequence (`FRD-126`), in the one place that owns its order.

Every guarantee this layer makes is a guarantee about order:

    rate limit before the pipeline   or a refused request pays for a classifier call
    declaration after routing        or a cap is checked against a model that never serves it
    thinking after routing           or a budget is validated against the wrong model
    reservation last                 or it is made against the model the caller *named*

A surface parses its wire format and calls :func:`prepare_for_dispatch`; it never calls the steps
itself (`test_surface_layering.py`). Every verb then reaches its model along a chain that asks the
same conditions at every hop — an answer or a stream (`pipeline.dispatch`), vectors
(:func:`embed_along_chain`) or a ranking (:func:`rank`), each with the chain its kind has
(`FRD-310`, `test_every_dispatch_applies_the_conditions.py`).
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Request

from aira_common.fallback import FallbackKind
from aira_common.observability import set_span_attributes
from aira_gateway.api.gemini.errors import GeminiHTTPError
from aira_gateway.api.serving.conditions import installation_requirements
from aira_gateway.api.serving.context import (
    COUNT_METHOD,
    catalog_of,
    declared_routing,
    embedding_bounds,
    use_case_of,
)
from aira_gateway.api.serving.controls import (
    RERANK_METHOD,
    cache_prefix_wanted,
    cache_ttl_for,
    check_attachment_bounds,
    check_declaration,
    check_not_empty,
    check_rerank_shape,
    check_sampling,
    check_tools_permitted,
    enforce_pre_dispatch,
    guard_before_work,
    prompt_texts,
    refuse_unless_live,
    resolve_reasoning,
)
from aira_gateway.api.serving.fallbacks import (
    embedding_fit,
    embedding_requirements,
    fallbacks_for,
    ranking_fit,
    ranking_requirements,
)
from aira_gateway.api.serving.pipeline_run import (
    reads_each_text,
    run_pipeline,
    run_pipeline_over_rerank,
    run_pipeline_over_texts,
)
from aira_gateway.audit import AuditTrail
from aira_gateway.budgets.service import Reservation
from aira_gateway.catalog import ModelDeclaration
from aira_gateway.core.canonical import (
    CanonicalEmbeddingRequest,
    CanonicalRequest,
    CanonicalRerankRequest,
    RankedRecords,
)
from aira_gateway.embedding import check_shape as check_embedding_shape
from aira_gateway.embedding import validate as validate_embedding
from aira_gateway.explaining import TRAIL_STATE
from aira_gateway.pipeline.dispatch import (
    Fit,
    Permits,
    answer_with_fallback,
)
from aira_gateway.requirements import (
    GenerationSupported,
    MediaTypesSupported,
    OutputCapAccepted,
    SamplingAccepted,
    SamplingExpressible,
    SchemaExpressible,
    SpeechSupported,
    StructuredOutputSupported,
    ThinkingHonoured,
    ToolsSupported,
    permits,
    set_sampling,
)
from aira_gateway.state import providers_of, settings_of
from aira_gateway.technical import technical_of
from aira_gateway.telemetry import model_call_span
from aira_gateway.thinking import ThinkingRejected, check_budget_fits, reserved_tokens
from aira_gateway.thinking import resolve as resolve_thinking
from aira_gateway.upstreams.base import DialectUnsupported, Upstream, can_count, can_rank


@dataclass(slots=True)
class Prepared:
    """Everything the pre-dispatch sequence decided, handed over in one piece."""

    canonical: CanonicalRequest | None
    embed: CanonicalEmbeddingRequest | None
    fallbacks: tuple[str, ...]
    declaration: ModelDeclaration
    reservation: Reservation
    #: What the caller is told about their request having been changed (`FRD-309`). Carried here
    #: because the pipeline runs before there is an answer; applied once, by `answers.annotate`.
    notices: tuple[str, ...] = ()
    #: The request as the caller made it — after the pipeline, before any model's defaults. What a
    #: chain starts from and its conditions ask about; ``canonical`` is this fitted to the model
    #: routing chose, and every other candidate is fitted the same way (`fitting`).
    asked: CanonicalRequest | None = None
    #: A ranking request (`FRD-147`), after the pipeline, with the model's addressing.
    rerank: CanonicalRerankRequest | None = None

    @property
    def model(self) -> str:
        """The model that will actually serve this — after routing, not as the caller spelled it."""
        if self.canonical is not None:
            return self.canonical.model
        if self.rerank is not None:
            return self.rerank.model
        assert self.embed is not None
        return str(self.embed.model)


async def prepare_for_dispatch(
    request: Request,
    trail: AuditTrail,
    *,
    method: str,
    canonical: CanonicalRequest | None = None,
    reasoning_asked_for: bool | None = None,
    embed: CanonicalEmbeddingRequest | None = None,
    requested_output: int | None = None,
    default_task_type: str | None = None,
    rerank: CanonicalRerankRequest | None = None,
) -> Prepared:
    """Run the whole pre-dispatch sequence, in order (see the module docstring)."""
    # Kept where the response can read it: its headers say which model answered and what the
    # pipeline did (`FRD-628` FR-2), from this trail, whichever surface and exit answers.
    setattr(request.state, TRAIL_STATE, trail)
    # First: a use case that is unknown here or retired must not spend an allowance or reach a
    # classifier.
    await refuse_unless_live(request, use_case_of(request))
    if rerank is not None:
        return await _prepare_rerank(request, trail, rerank)
    if canonical is not None:
        # Recorded before anything can refuse, so a refused request still shows it offered tools.
        trail.tools_declared = len(canonical.tools)
        # Requests that can never succeed are refused before they spend an allowance.
        check_not_empty(canonical)
        check_attachment_bounds(request, canonical)
        check_sampling(canonical)
        await check_tools_permitted(request, canonical)
        canonical = await resolve_reasoning(request, canonical, asked_for=reasoning_asked_for)
    if embed is not None:
        # The same rule for an embedding: an empty or oversized batch is refused before the rate
        # limit takes its weight, or one caller's unservable batch spends the use case's allowance.
        check_embedding_shape(embed, embedding_bounds(request))

    # An embedding batch weighs one request per text (`FRD-113` FR-6) — and, where the pipeline
    # reads each text, one more per title it reads (`FRD-155`), as a ranking does.
    units = embed.size if embed is not None else 1
    if embed is not None and embed.titled and await reads_each_text(request):
        units += embed.titled
    await guard_before_work(request, units=units)

    fallbacks: tuple[str, ...] = ()
    notices: tuple[str, ...] = ()
    if canonical is not None:
        canonical, fallbacks, notices = await run_pipeline(request, canonical, trail)
        # The catalogue's provider and publisher too (`FRD-507`): a catalogued model is served by
        # its adapter even when configuration does not name it.
        routed = await catalog_of(request).declaration(canonical.model)
        if (
            providers_of(request).provider_for(canonical.model, routed.provider, routed.publisher)
            is None
        ):
            raise GeminiHTTPError(404, f"Model '{canonical.model}' not found.", "NOT_FOUND")
    elif embed is not None:
        embed = await run_pipeline_over_texts(request, embed, trail)
        # As for generation above: a model nothing serves is a 404 before anything is reserved.
        declared = await catalog_of(request).declaration(embed.model)
        if (
            providers_of(request).provider_for(embed.model, declared.provider, declared.publisher)
            is None
        ):
            raise GeminiHTTPError(404, f"Model '{embed.model}' not found.", "NOT_FOUND")
        fallbacks = await fallbacks_for(request, FallbackKind.EMBED)

    served = canonical.model if canonical is not None else (embed.model if embed else "")
    declaration = await check_declaration(
        request,
        model=served,
        method=method,
        requested=requested_output,
        speech=canonical is not None and canonical.speech is not None,
    )

    asked = canonical
    if canonical is not None:
        canonical = await fitted(request, canonical, declaration)
        # The resolved budget against the cap that will be sent: a budget that fills the
        # allowance it is drawn from is the caller's `400`, not the provider's refusal.
        check_budget_fits(canonical.thinking, canonical.max_output_tokens)
    if embed is not None:
        embed = validate_embedding(
            embed, declaration, embedding_bounds(request), default_task_type=default_task_type
        )
        # The catalogue's addressing, as for generation: a catalogued model on a regional
        # platform has nowhere to be sent without it (`FRD-507`).
        embed = embed.model_copy(update={"addressing": declaration.addressing})

    if method == COUNT_METHOD:
        # Free at the vendor and booked as nothing (`FRD-155`): holding back what an answer could
        # cost would refuse a count, near a limit, for spending it never does.
        reservation = await enforce_pre_dispatch(
            request, model=served, max_output_tokens=None, units=0, answers_in_tokens=False
        )
    else:
        reservation = await enforce_pre_dispatch(
            request,
            model=served,
            max_output_tokens=requested_output,
            attachments=[part.media_type for part in canonical.attachments] if canonical else None,
            units=units,
            input_texts=(
                prompt_texts(canonical) if canonical is not None else embed.texts if embed else ()
            ),
            extra_tokens=reserved_tokens(canonical.thinking, declaration) if canonical else 0,
        )
    # Last, so the span describes what will actually be dispatched, not what the caller sent.
    describe_on_the_span(canonical, embed)
    # Every control passed: what follows is the model chain (`FRD-630`).
    technical_of(request).mark("dispatched")
    return Prepared(canonical, embed, fallbacks, declaration, reservation, notices, asked)


async def _prepare_rerank(
    request: Request, trail: AuditTrail, rerank: CanonicalRerankRequest
) -> Prepared:
    """The same sequence for a ranking request (`FRD-147` FR-6), in the same order.

    Use case, then the refusals that need no model, then the rate limit at the request's weight —
    one per ranking unit, the provider's, or one per text where the pipeline reads each text — then
    the pipeline over every text, the declaration, and the reservation last. Nothing is reserved
    for output: a ranking answers no text. Called once the use case is known to be live, as every
    verb is.
    """
    check_rerank_shape(rerank, settings_of(request).rerank_max_records)
    # A step that reads each text calls a model for each, so the ranking weighs what it makes the
    # pipeline do — as an embedding batch weighs one per text — or 200 records were 401 model calls
    # at the rate limit's weight of two.
    units = rerank.units
    if await reads_each_text(request):
        units = max(units, len(rerank.texts()))
    await guard_before_work(request, units=units)
    rerank = await run_pipeline_over_rerank(request, rerank, trail)
    declaration = await check_declaration(
        request, model=rerank.model, method=RERANK_METHOD, requested=None
    )
    rerank = rerank.model_copy(update={"addressing": declaration.addressing})
    held = await enforce_pre_dispatch(
        request,
        model=rerank.model,
        max_output_tokens=None,
        units=rerank.units,
        # The input figure is the ranking unit (FR-7), so that is what is held back for it — at the
        # input rate it is booked at, or a ranker priced on input alone reserves nothing.
        input_units=rerank.units,
        answers_in_tokens=False,
    )
    set_span_attributes({"aira.rerank.records": len(rerank.records)})
    fallbacks = await fallbacks_for(request, FallbackKind.RERANK)
    technical_of(request).mark("dispatched")
    return Prepared(None, None, fallbacks, declaration, held, rerank=rerank)


async def fitted(
    request: Request, asked: CanonicalRequest, declaration: ModelDeclaration
) -> CanonicalRequest:
    """``asked``, as it is sent to the model ``declaration`` describes.

    The caller's own settings stay the caller's. What the caller left to the model is that model's:
    the output cap it declares as its default (`FRD-114` FR-2), its default thinking (`FRD-111`),
    the cache marker it can honour (`FRD-133`) — and its addressing. Asked of the model routing
    chose by `prepare_for_dispatch` and of every other candidate by `fitting`, so a fallback is
    never sent the defaults of the model in front of it.
    """
    thinking = resolve_thinking(asked.thinking, declaration)
    return asked.model_copy(
        update={
            **sampling_defaults(request, asked, declaration),
            "thinking": thinking,
            "thinking_from_default": asked.thinking is None and thinking is not None,
            "cache_prefix": await cache_prefix_wanted(request, declaration),
            "cache_ttl": await cache_ttl_for(request),
            "addressing": declaration.addressing,
            # The model's default when the caller set none, so the cap that applies is the one
            # this installation declared, not the vendor's.
            "max_output_tokens": declaration.output_cap(asked.max_output_tokens),
        }
    )


def sampling_defaults(
    request: Request, asked: CanonicalRequest, declaration: ModelDeclaration
) -> dict[str, float | int]:
    """The model's sampling defaults for the controls the caller left unset (`FRD-146` FR-20).

    Only where the model's dialect can say the control: a default is the installation's choice
    and not the caller's request, so a dialect without `top_k` is sent none rather than refused
    over a value nobody asked it for.
    """
    defaults = declaration.sampling_defaults()
    if not defaults:
        return {}
    adapter = providers_of(request).provider_for(
        declaration.name, declaration.provider, declaration.publisher
    )
    expressed: frozenset[str] = getattr(adapter, "sampling_controls", frozenset())
    return {
        control: value
        for control, value in defaults.items()
        if getattr(asked, control) is None and control in expressed
    }


def fitting(request: Request) -> Fit:
    """`fitted` for each candidate of a chain, or why the candidate cannot be sent the request.

    What is the caller's `400` for the model routing chose — a thinking setting it does not offer,
    a budget that does not fit inside its output cap — is a reason to pass over any other
    candidate: the request was valid where it was addressed, and another candidate may take it.
    """
    catalog = catalog_of(request)

    async def fit(addressed: CanonicalRequest) -> CanonicalRequest | str:
        declaration = await catalog.declaration(addressed.model)
        try:
            candidate = await fitted(request, addressed, declaration)
            check_budget_fits(candidate.thinking, candidate.max_output_tokens)
        except ThinkingRejected as exc:
            return exc.message
        return candidate

    return fit


async def requirements_for(request: Request, canonical: CanonicalRequest | None) -> Permits:
    """What a candidate must satisfy to serve this request (`ADR-0012` §3).

    Residency, approval (`FRD-307`), the use case's release (`FRD-308`) and a price where spend is
    capped always apply — they are properties of the installation, and a pipeline step asks them
    too (`conditions.installation_requirements`). The rest only when the request asks for that
    feature.

    ``canonical`` is the request **as the caller made it** (`Prepared.asked`): a condition is about
    what was asked for, and a default the model in front of a candidate declares was not.
    """
    registry = providers_of(request)
    catalog = catalog_of(request)
    checks = await installation_requirements(request)
    if canonical is not None and canonical.speech is None:
        # Every candidate writes text: a chain written for one kind of request may name a model
        # of another, and it is passed over by name rather than called (`FRD-310`).
        checks.append(GenerationSupported(catalog))
    if canonical is not None and canonical.media_types:
        checks.append(MediaTypesSupported(catalog, canonical.media_types))
    if canonical is not None and canonical.structured:
        # Whether the *model* offers structured output and whether the *dialect* can carry this
        # schema are separate questions (`ADR-0011` rule 3).
        checks.append(StructuredOutputSupported(catalog))
    if canonical is not None and canonical.response_schema is not None:
        # A JSON Schema document is carried as written, and a provider that cannot take it says so
        # in a 400 the caller reads (`FRD-143`); the OpenAPI subset is ours, so it is ours to check.
        checks.append(SchemaExpressible(registry, canonical.response_schema, catalog))
    if canonical is not None and canonical.thinking is not None:
        checks.append(ThinkingHonoured(catalog, canonical.thinking))
    if canonical is not None and canonical.max_output_tokens is not None:
        checks.append(OutputCapAccepted(catalog, canonical.max_output_tokens))
    if canonical is not None and canonical.sampling_requested:
        checks.append(SamplingExpressible(registry, canonical.sampling_requested, catalog))
    if canonical is not None and set_sampling(canonical):
        checks.append(SamplingAccepted(catalog, canonical))
    if canonical is not None and canonical.tools:
        checks.append(ToolsSupported(catalog))
    if canonical is not None and canonical.speech is not None:
        checks.append(SpeechSupported(registry, catalog))
    return permits(checks)


async def embed_along_chain(
    request: Request, prepared: Prepared, trail: AuditTrail
) -> list[list[float]]:
    """Send a prepared embedding request along its chain (`FRD-310`), and say on ``trail`` which
    model gave the vectors and who was passed over.

    The chain is the use case's own, empty unless its administrators set one; each candidate
    meets every condition of the installation and gives vectors of the width the model asked for
    would have given, or is passed over by name (`fallbacks.embedding_fit`).
    """
    asked = prepared.embed
    assert asked is not None

    # The one verb, called only on a candidate the chain let through — and marked where it is
    # made, so each model tried leaves its own model-access record (`FRD-619`).
    async def embedded(
        provider: Upstream, embedding: CanonicalEmbeddingRequest
    ) -> list[list[float]]:
        with model_call_span(embedding.model, purpose="embed"):
            return await provider.embed(embedding)

    answered = await answer_with_fallback(
        providers_of(request),
        asked,
        prepared.fallbacks,
        embedded,
        permits=await embedding_requirements(request),
        routing_of=await declared_routing(request),
        fit=embedding_fit(request, asked),
    )
    trail.served_by(answered.model, answered.candidate_index)
    trail.passed_over(answered.skipped, answered.failed)
    return answered.value


async def rank(request: Request, prepared: Prepared, trail: AuditTrail) -> RankedRecords:
    """Send a prepared ranking request along its chain (`FRD-310`), with every condition a chain
    applies, and say on ``trail`` which model ranked and who was passed over.

    An adapter that cannot rank is refused by name, as a dialect that cannot say a request is
    (`FRD-147` FR-1) — passed over at a fallback, the refusal where no candidate is left.
    """
    rerank = prepared.rerank
    assert rerank is not None

    # The one verb, called only on a candidate the chain let through. `RankingSupported` has asked
    # whether its adapter ranks; asked again so a ranking is never sent where nothing can take it.
    async def ranked(provider: Upstream, records: CanonicalRerankRequest) -> RankedRecords:
        if not can_rank(provider):
            raise DialectUnsupported(
                f"Model '{records.model}' is served by an adapter that cannot rank."
            )
        with model_call_span(records.model, purpose="rerank"):
            return await provider.rerank(records)

    answered = await answer_with_fallback(
        providers_of(request),
        rerank,
        prepared.fallbacks,
        ranked,
        permits=await ranking_requirements(request),
        routing_of=await declared_routing(request),
        fit=ranking_fit(request),
    )
    trail.served_by(answered.model, answered.candidate_index)
    trail.passed_over(answered.skipped, answered.failed)
    return answered.value


async def count(request: Request, prepared: Prepared, trail: AuditTrail) -> int:
    """Count a prepared request's tokens with the vendor's own tokenizer (`FRD-155`), at the
    endpoint it does not charge for, and say on ``trail`` which model counted.

    **The model routing chose and no other.** A count is a fact about one tokenizer, so the use
    case's chain is not walked: another model's figure answers a question nobody asked. The
    conditions every chain applies still hold for that one model — residency, release, what it
    can read — because the whole request reaches its vendor. A model whose vendor counts nothing
    for this gateway is refused by name, never estimated: an estimate here would be presented as
    the vendor's figure.
    """
    asked = prepared.asked
    assert asked is not None

    async def counted(provider: Upstream, candidate: CanonicalRequest) -> int:
        if not can_count(provider):
            raise DialectUnsupported(
                f"Model '{candidate.model}' is served by an adapter whose vendor counts no tokens "
                "for this gateway, and its count is not estimated: a figure worked out here would "
                "be another tokenizer's, presented as this model's."
            )
        with model_call_span(candidate.model, purpose="count"):
            return await provider.count_tokens(candidate)

    answered = await answer_with_fallback(
        providers_of(request),
        asked,
        (),
        counted,
        permits=await requirements_for(request, asked),
        routing_of=await declared_routing(request),
        fit=fitting(request),
    )
    trail.served_by(answered.model, answered.candidate_index)
    trail.passed_over(answered.skipped, answered.failed)
    return answered.value


def describe_on_the_span(
    canonical: CanonicalRequest | None, embed: CanonicalEmbeddingRequest | None
) -> None:
    """What this request *is*, on its span (`FRD-110`, `FRD-112`, `FRD-113` §9).

    Absent rather than zero: `set_span_attributes` drops `None`, so an unresolved value leaves no
    attribute. The embedding figures are the resolved ones — what was sent, not what was typed.
    """
    attributes: dict[str, object] = {}
    if canonical is not None:
        attributes["aira.request.parts"] = sum(len(message.parts) for message in canonical.messages)
        attachments = canonical.attachments
        if attachments:
            attributes["aira.request.attachment_bytes"] = sum(
                len(part.data) for part in attachments
            )
        schema = canonical.response_schema or canonical.response_json_schema
        if schema is not None:
            attributes["aira.response_schema"] = True
            # The schema's own fingerprint, so the span and anything else that names a schema
            # name it alike (`FRD-112` §6) — in whichever vocabulary it was written.
            attributes["aira.response_schema.digest"] = schema.digest()
    if embed is not None:
        attributes["aira.embedding.batch_size"] = embed.size
        attributes["aira.embedding.task_type"] = embed.task_type
        attributes["aira.embedding.dimensions"] = embed.dimensions
    set_span_attributes(attributes)
