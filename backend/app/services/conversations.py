"""Conversational orchestration service."""

import json
import logging
import re
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

import httpx
from redis import Redis
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agriculture.engine import AgriculturalDecisionEngine
from app.agriculture.thresholds import AgriculturalThresholds, load_default_thresholds
from app.agriculture.types import DecisionType
from app.conversation.agricultural_pipeline import AgriculturalChatPipeline, FarmerContext
from app.conversation.agricultural_tools import (
    DatabaseFarmerContextTool,
    DatabaseWeatherContextTool,
)
from app.conversation.explanation import WeatherExplanationService
from app.conversation.formatting import format_assistant_markdown
from app.conversation.gemini import GeminiChatService
from app.conversation.intents import WeatherIntent, detect_intent
from app.conversation.weather_tool import WeatherResult, WeatherTool
from app.core.config import get_settings
from app.domain.models import Conversation, Message, MessageRole
from app.rag.embeddings import RedisCachedEmbeddingProvider, create_embedding_provider
from app.rag.postgres import PgVectorChunkRepository
from app.rag.retrieval import RetrievalService
from app.rag.types import RetrievedChunk
from app.schemas.conversation import ConversationMessageRequest
from app.services.recommendations import persist_irrigation_recommendation

logger = logging.getLogger(__name__)


class ConversationNotFoundError(Exception):
    """Raised when a conversation is not owned by the requesting user."""


@dataclass(frozen=True)
class AgriculturalKnowledgeResult:
    """Source metadata for agricultural answers that do not produce a rule decision."""

    citations: list[dict[str, object]]


class _RequestRetrievalCache:
    """Memoize identical retrieval calls for the lifetime of one message request."""

    def __init__(self, retrieval: RetrievalService) -> None:
        self.retrieval = retrieval
        self.results: dict[tuple[object, ...], list] = {}

    def retrieve(self, query: str, **kwargs):
        key = query if not kwargs else (query, repr(sorted(kwargs.items())))
        if key not in self.results:
            self.results[key] = self.retrieval.retrieve(query, **kwargs)
        return list(self.results[key])


def handle_message(
    session: Session,
    user_id: UUID,
    request: ConversationMessageRequest,
    *,
    gemini_client: httpx.Client | None = None,
    embedding_client: httpx.Client | None = None,
    cache_redis_client: Redis | None = None,
    weather_client: httpx.Client | None = None,
    weather_redis_client: Redis | None = None,
    stream_callback: Callable[[str], None] | None = None,
) -> tuple[Conversation, Message, WeatherIntent, WeatherResult | None]:
    request_started = time.perf_counter()
    conversation = None
    if request.conversation_id is not None:
        conversation = session.scalar(
            select(Conversation).where(
                Conversation.id == request.conversation_id,
                Conversation.user_id == user_id,
            )
        )
        if conversation is None:
            raise ConversationNotFoundError
    if conversation is None:
        conversation = Conversation(
            user_id=user_id, farm_id=request.farm_id, language=request.language
        )
        session.add(conversation)
        session.flush()

    stage_started = time.perf_counter()
    intent = detect_intent(request.content)
    logger.info(
        "chat stage=intent duration_ms=%d",
        round((time.perf_counter() - stage_started) * 1000),
    )
    user_message = Message(
        conversation_id=conversation.id,
        sender_id=user_id,
        role=MessageRole.USER,
        content=request.content,
    )
    session.add(user_message)
    session.flush()

    agricultural_result = None
    knowledge_result = None
    retrieval_service = None
    agricultural_pipeline = None
    retrieved: list[RetrievedChunk] = []
    farmer_knowledge_context: FarmerContext | None = None
    explicit_farming_action = any(
        term in request.content.casefold()
        for term in (
            "irrigat",
            "water",
            "spray",
            "pesticide",
            "fertil",
            "sow",
            "plant",
            "soybean",
            "soya",
            "cotton",
            "rainfed",
            "variet",
            "pest",
            "disease",
        )
    )
    agricultural_question = (
        _is_agricultural_question(request.content)
        and (intent == WeatherIntent.UNKNOWN or explicit_farming_action)
    ) or (intent == WeatherIntent.UNKNOWN and not _is_clearly_general_question(request.content))
    if agricultural_question:
        stage_started = time.perf_counter()
        try:
            if cache_redis_client is not None:
                retrieval_service = _retrieval_service(
                    session, embedding_client, cache_redis_client
                )
            elif embedding_client is not None:
                retrieval_service = _retrieval_service(session, embedding_client)
            else:
                retrieval_service = _retrieval_service(session)
        except (SQLAlchemyError, RuntimeError, ValueError) as error:
            logger.warning(
                "Agricultural retrieval setup failed; continuing without source retrieval (%s)",
                type(error).__name__,
            )
        finally:
            logger.info(
                "chat stage=rag_setup duration_ms=%d",
                round((time.perf_counter() - stage_started) * 1000),
            )
        if retrieval_service is not None:
            retrieval_service = _RequestRetrievalCache(retrieval_service)
            stage_started = time.perf_counter()
            try:
                agricultural_pipeline = AgriculturalChatPipeline(
                    DatabaseFarmerContextTool(session),
                    DatabaseWeatherContextTool(session),
                    AgriculturalDecisionEngine(_load_thresholds()),
                    retrieval_service,
                )
                agricultural_result = agricultural_pipeline.answer(
                    user_id,
                    request.content,
                    language=request.language,
                    farm_id=request.farm_id or conversation.farm_id,
                )
                if agricultural_result.decision.decision_type == DecisionType.IRRIGATION:
                    persist_irrigation_recommendation(
                        session,
                        user_id,
                        agricultural_result.farmer.farm_id,
                        agricultural_result.farmer.farmer_crop_id,
                        agricultural_result.decision,
                        generated_at=agricultural_result.generated_at,
                    )
            except ValueError:
                agricultural_result = None
            except (SQLAlchemyError, RuntimeError) as error:
                logger.warning(
                    "Agricultural decision context failed; continuing with available context (%s)",
                    type(error).__name__,
                )
                agricultural_result = None
            finally:
                logger.info(
                    "chat stage=agricultural_pipeline duration_ms=%d",
                    round((time.perf_counter() - stage_started) * 1000),
                )
    if agricultural_question and agricultural_result is None:
        knowledge_retriever = getattr(agricultural_pipeline, "retrieve_knowledge", None)
        if callable(knowledge_retriever):
            try:
                retrieved, farmer_knowledge_context = knowledge_retriever(
                    user_id,
                    request.content,
                    language=request.language,
                    farm_id=request.farm_id or conversation.farm_id,
                )
            except (SQLAlchemyError, RuntimeError, ValueError) as error:
                logger.warning(
                    "Agricultural profile retrieval failed; answering with available context (%s)",
                    type(error).__name__,
                )
        elif retrieval_service is not None:
            try:
                retrieved = retrieval_service.retrieve(request.content)
            except (SQLAlchemyError, RuntimeError, ValueError) as error:
                logger.warning(
                    "Agricultural source retrieval failed; answering with available context (%s)",
                    type(error).__name__,
                )
        sources = RetrievalService.source_documents(retrieved)
        knowledge_result = AgriculturalKnowledgeResult(citations=sources)
    result = None
    if agricultural_result is None and intent != WeatherIntent.UNKNOWN:
        stage_started = time.perf_counter()
        result = WeatherTool(
            session,
            user_id,
            request.farm_id or conversation.farm_id,
            http_client=weather_client,
            redis_client=weather_redis_client,
        ).run(intent)
        logger.info(
            "chat stage=weather duration_ms=%d",
            round((time.perf_counter() - stage_started) * 1000),
        )
    fallback_explanation = (
        agricultural_result.explanation
        if agricultural_result is not None
        else _knowledge_context(
            request.content,
            retrieved,
            result,
            request.language,
            farmer_knowledge_context,
        )
        if knowledge_result is not None
        else _agricultural_help()
        if agricultural_question and result is None
        else "I can help with current weather, forecasts, rainfall, and weather warnings."
        if intent == WeatherIntent.UNKNOWN
        else WeatherExplanationService().explain(result, request.language)
    )
    if result is not None and result.weather_stale:
        explanation = WeatherExplanationService().explain(result, request.language)
    elif (
        agricultural_result is not None
        and agricultural_result.decision.decision_type == DecisionType.IRRIGATION
    ):
        explanation = agricultural_result.explanation
    else:
        gemini = (
            GeminiChatService(get_settings(), gemini_client)
            if gemini_client is not None
            else GeminiChatService(get_settings())
        )
        logger.info("chat Gemini calls=1 streaming=%s", stream_callback is not None)
        stage_started = time.perf_counter()
        if stream_callback is None:
            explanation = gemini.respond(request.content, request.language, fallback_explanation)
        else:
            streamed_parts = []
            for part in gemini.respond_stream(
                request.content, request.language, fallback_explanation
            ):
                stream_callback(part)
                streamed_parts.append(part)
            explanation = "".join(streamed_parts)
        logger.info(
            "chat stage=gemini duration_ms=%d",
            round((time.perf_counter() - stage_started) * 1000),
        )
    assistant_message = Message(
        conversation_id=conversation.id,
        role=MessageRole.ASSISTANT,
        content=format_assistant_markdown(explanation),
    )
    session.add(assistant_message)
    session.flush()
    logger.info(
        "chat service duration_ms=%d llm_calls=%d",
        round((time.perf_counter() - request_started) * 1000),
        int(
            not (
                result is not None
                and result.weather_stale
                or agricultural_result is not None
                and agricultural_result.decision.decision_type == DecisionType.IRRIGATION
            )
        ),
    )
    return (
        conversation,
        assistant_message,
        intent,
        agricultural_result or knowledge_result or result,
    )


def _is_agricultural_question(content: str) -> bool:
    normalized = content.casefold()
    return any(
        _contains_agricultural_term(normalized, term)
        for term in (
            "irrigat",
            "spray",
            "pesticide",
            "fertil",
            "disease",
            "pest",
            "crop",
            "soil",
            "soybean",
            "soya",
            "cotton",
            "sugarcane",
            "sugar cane",
            "wheat",
            "leaf spot",
            "कृषि",
            "गन्ना",
            "ऊस",
            "कांदा",
            "माती",
            "मृदा",
            "खत",
            "रोग",
            "कीड",
            "सिंचन",
        )
    )


def _contains_agricultural_term(content: str, term: str) -> bool:
    if term.isascii():
        return term in content
    for match in re.finditer(re.escape(term), content):
        before = content[match.start() - 1] if match.start() else ""
        after = content[match.end()] if match.end() < len(content) else ""
        if not _is_unicode_word_character(before) and not _is_unicode_word_character(after):
            return True
    return False


def _is_unicode_word_character(character: str) -> bool:
    return bool(character) and unicodedata.category(character)[0] in {"L", "M", "N"}


def _is_clearly_general_question(content: str) -> bool:
    normalized = " ".join(content.casefold().split()).strip("!?.,")
    if normalized in {
        "hello",
        "hi",
        "hey",
        "good morning",
        "good afternoon",
        "good evening",
        "thanks",
        "thank you",
    }:
        return True
    return normalized.startswith(
        (
            "what is ",
            "what are ",
            "what can ",
            "what do ",
            "what does ",
            "what should ",
            "who is ",
            "where is ",
            "when is ",
            "how many ",
            "how far ",
            "how ",
            "why ",
            "which ",
            "can you ",
            "could you ",
            "do you ",
            "does ",
            "is ",
            "are ",
            "will ",
            "tell me ",
            "explain ",
            "define ",
            "translate ",
        )
    )


def _retrieval_service(
    session: Session,
    client: httpx.Client | None = None,
    cache_client: Redis | None = None,
) -> RetrievalService:
    """Build the pgvector-backed RAG service with the migration's 1536 dimensions."""
    settings = get_settings()
    repository = PgVectorChunkRepository(session.get_bind())
    embeddings = create_embedding_provider(settings, client=client)
    if embeddings is not None and cache_client is not None:
        embeddings = RedisCachedEmbeddingProvider(
            embeddings,
            cache_client,
            settings.rag_embedding_cache_ttl_seconds,
        )
    return RetrievalService(
        repository,
        embeddings,
        settings.rag_minimum_score,
        settings.rag_retrieval_top_k,
    )


def _load_thresholds() -> AgriculturalThresholds:
    path = get_settings().agricultural_thresholds_path
    return AgriculturalThresholds.from_json(path) if path else load_default_thresholds()


def _agricultural_help() -> str:
    return (
        "I can help with irrigation, spraying, sowing, and weather risk. "
        "Try a specific question such as 'Should I irrigate today?' or 'Is it safe to spray?'"
    )


def _knowledge_context(
    question: str,
    retrieved: list[RetrievedChunk],
    weather_result: WeatherResult | None,
    language: str,
    farmer: FarmerContext | None = None,
) -> str:
    sections = [f"Agricultural question: {question}"]
    if farmer is not None:
        profile = ", ".join(
            f"{label}={value}"
            for label, value in (
                ("crop", farmer.crop),
                ("location", farmer.region or farmer.location),
                ("soil", farmer.soil_type),
                ("crop stage", farmer.growth_stage),
            )
            if value
        )
        if profile:
            sections.append(f"Known farmer profile context: {profile}")
    if retrieved:
        sections.append(
            "Retrieved agricultural source excerpts (cite the exact title, institution, "
            "publication date, and PDF page number when available; regional differences "
            "must be identified and other-state advice must not be presented as local):\n"
            + json.dumps(RetrievalService.context(retrieved), ensure_ascii=False)
        )
    else:
        sections.append("No verified agricultural source excerpts matched this question.")
    if weather_result is not None:
        sections.append(WeatherExplanationService().explain(weather_result, language))
    return "\n\n".join(sections)
