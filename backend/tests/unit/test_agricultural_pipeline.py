from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError

from app.agriculture.engine import AgriculturalDecisionEngine
from app.agriculture.thresholds import (
    AgriculturalThresholds,
    CropProfile,
    IrrigationForecast,
    IrrigationProfile,
    IrrigationProfileSource,
    IrrigationSoilMoisture,
)
from app.agriculture.types import (
    Decision,
    DecisionType,
    DecisionValue,
    RiskLevel,
    WeatherSnapshot,
)
from app.api.v1.routes import conversations as conversation_route
from app.conversation.agricultural_pipeline import (
    AgriculturalChatPipeline,
    AgriculturalPipelineResult,
    ExtractedEntities,
    FarmerContext,
    WeatherContext,
)
from app.domain.models import Conversation, Message, MessageRole, User
from app.rag.embeddings import HashEmbeddingProvider
from app.rag.ingestion import DocumentIngestionService
from app.rag.repository import InMemoryChunkRepository
from app.rag.retrieval import RetrievalService
from app.rag.types import SourceMetadata
from app.schemas.conversation import ConversationMessageRequest, WeatherMetadata
from app.services import conversations as conversation_service
from app.services.conversations import AgriculturalKnowledgeResult, _is_agricultural_question

FARM_ID = uuid4()
USER_ID = uuid4()


def test_request_retrieval_cache_reuses_identical_query() -> None:
    class Retrieval:
        calls = 0

        def retrieve(self, query: str, **_kwargs):
            self.calls += 1
            return [query]

    retrieval = Retrieval()
    cached = conversation_service._RequestRetrievalCache(retrieval)

    assert cached.retrieve("same query") == ["same query"]
    assert cached.retrieve("same query") == ["same query"]
    assert retrieval.calls == 1


def test_weather_forecast_mentions_of_a_farm_stay_on_the_weather_path() -> None:
    assert not _is_agricultural_question("What is the forecast for my farm tomorrow?")
    assert not _is_agricultural_question("उद्या माझ्या शेतात पाऊस पडेल का?")
    assert _is_agricultural_question("Should I irrigate my wheat tomorrow?")
    assert _is_agricultural_question("Which soybean varieties are recommended?")


def test_knowledge_only_question_retrieves_using_farmer_profile() -> None:
    repository = InMemoryChunkRepository()
    provider = HashEmbeddingProvider()
    DocumentIngestionService(repository, provider, {"Agriculture Department"}).ingest(
        b"Recommended soybean varieties for cultivation.",
        "text/plain",
        SourceMetadata(
            source_id="soybean-varieties",
            title="Soybean varieties",
            publisher="Agriculture Department",
            trusted=True,
            crop="soybean",
            soil_type="loam",
            crop_stage="vegetative",
            language="en",
        ),
    )

    retrieved, farmer = pipeline(RetrievalService(repository, provider)).retrieve_knowledge(
        USER_ID,
        "Which soybean varieties are recommended?",
        language="en",
        farm_id=FARM_ID,
    )

    assert farmer is not None
    assert farmer.crop == "soybean"
    assert farmer.location == "Pune"
    assert [item.chunk.metadata.source_id for item in retrieved] == ["soybean-varieties"]


class FarmerTool:
    def get_context(self, user_id: object, farm_id: object, crop: str | None) -> FarmerContext:
        return FarmerContext(
            FARM_ID,
            "Green Farm",
            "Pune",
            "loam",
            "drip",
            40,
            "soybean",
            "vegetative",
            region="Pune",
        )


class WeatherTool:
    def get_context(self, farm_id: object, *, forecast_horizon_days: int = 3) -> WeatherContext:
        return WeatherContext(
            4,
            12,
            24,
            60,
            8,
            forecast_horizon_days,
            forecast_weather=(WeatherSnapshot(datetime.now(UTC), rainfall_mm=12),),
        )


def engine() -> AgriculturalDecisionEngine:
    return AgriculturalDecisionEngine(
        AgriculturalThresholds(
            # Numeric values here are isolated test fixtures; production JSON
            # intentionally contains no irrigation-profile threshold values.
            irrigation_profiles=(
                IrrigationProfile(
                    crop="soybean",
                    growth_stage="vegetative",
                    soil_type="loam",
                    irrigation_type="drip",
                    region="Pune",
                    soil_moisture=IrrigationSoilMoisture(sufficient_percent=60),
                    forecast=IrrigationForecast(rainfall_lookahead_mm=10, horizon_days=3),
                    source=IrrigationProfileSource(
                        publisher="Test Agriculture Department",
                        document_title="Test irrigation profile",
                        source_uri="https://example.invalid/test-profile",
                        page_or_section="Test section",
                        source_region="Pune",
                        review_status="approved",
                        reviewed_by="Test agronomist",
                    ),
                ),
            ),
            spray_rainfall_lookahead_mm=2,
            spray_min_humidity_percent=40,
            spray_max_humidity_percent=80,
            spray_max_wind_speed_kph=15,
            sowing_min_temperature_celsius=18,
            sowing_max_temperature_celsius=32,
            sowing_rainfall_min_mm=5,
            sowing_rainfall_max_mm=25,
            crop_profiles={"soybean": CropProfile(15, 35)},
        )
    )


def pipeline(retrieval: RetrievalService | None = None) -> AgriculturalChatPipeline:
    return AgriculturalChatPipeline(FarmerTool(), WeatherTool(), engine(), retrieval)


def test_five_farmer_questions_run_through_tools_and_engine() -> None:
    questions = (
        (
            "Should I irrigate my soybean tomorrow?",
            DecisionType.IRRIGATION,
            DecisionValue.DO_NOT_IRRIGATE,
        ),
        ("Should I spray my soybean?", DecisionType.SPRAYING, DecisionValue.WAIT),
        ("Can I sow soybean now?", DecisionType.SOWING_WINDOW, DecisionValue.SUITABLE),
        ("Is there extreme weather risk?", DecisionType.EXTREME_WEATHER, DecisionValue.NEEDS_INPUT),
        (
            "Is the weather suitable for soybean?",
            DecisionType.CROP_WEATHER_COMPATIBILITY,
            DecisionValue.SUITABLE,
        ),
    )
    for question, decision_type, expected in questions:
        result = pipeline().answer(USER_ID, question, language="en", farm_id=FARM_ID)
        assert result.entities.requested_action == decision_type
        assert result.decision.decision == expected
        assert result.decision.deterministic is True
        assert result.decision.llm_explanation is None


def test_agricultural_knowledge_is_retrieved_with_citations() -> None:
    repository = InMemoryChunkRepository()
    ingestion = DocumentIngestionService(
        repository, HashEmbeddingProvider(), {"Agriculture Department"}
    )
    ingestion.ingest(
        (
            "Spraying should follow the approved product label and local guidance. "
            "Sugarcane stages should be considered. " + ("Sugarcane stages " * 100)
        ).encode(),
        "text/plain",
        SourceMetadata(
            "spray-1",
            "Spraying guide",
            "Agriculture Department",
            language="en",
            trusted=True,
        ),
    )
    result = pipeline(RetrievalService(repository, HashEmbeddingProvider())).answer(
        USER_ID, "Should I spray my soybean?", language="en", farm_id=FARM_ID
    )
    assert result.retrieved
    assert len(result.citations) == 1
    assert result.citations[0]["source_id"] == "spray-1"
    assert "Spraying guide" in result.explanation
    assert "Spraying should follow the approved product label" not in result.explanation
    assert not any(item.chunk.metadata.pesticide_review_required for item in result.retrieved)


def test_deterministic_irrigation_skips_rag_retrieval() -> None:
    class Retrieval:
        calls = 0

        def retrieve(self, *_args, **_kwargs):
            self.calls += 1
            return []

    retrieval = Retrieval()
    result = pipeline(retrieval).answer(
        USER_ID, "Should I irrigate my soybean tomorrow?", language="en", farm_id=FARM_ID
    )

    assert result.decision.decision_type is DecisionType.IRRIGATION
    assert retrieval.calls == 0


def test_pipeline_states_when_no_verified_guidance_is_available() -> None:
    result = pipeline().answer(
        USER_ID, "Should I spray my soybean?", language="en", farm_id=FARM_ID
    )

    assert "No verified agricultural guidance source passed retrieval filtering" in (
        result.explanation
    )


def test_generic_crop_question_keeps_farm_and_weather_context() -> None:
    result = pipeline().answer(
        USER_ID,
        "How is the weather affecting my crop today?",
        language="en",
        farm_id=FARM_ID,
    )

    assert result.entities.requested_action == DecisionType.CROP_WEATHER_COMPATIBILITY
    assert "Farm context: farm=Green Farm" in result.explanation
    assert "crop=soybean" in result.explanation
    assert "Verified weather: recent rainfall=4 mm" in result.explanation
    assert "forecast rainfall=12 mm" in result.explanation


def test_retrieval_query_includes_crop_farm_and_weather_signals() -> None:
    result = pipeline().answer(
        USER_ID, "Should I irrigate my soybean tomorrow?", language="en", farm_id=FARM_ID
    )
    query = AgriculturalChatPipeline._retrieval_query(
        "Should I irrigate my soybean tomorrow?",
        result.farmer,
        result.weather,
        result.entities,
    )

    assert "irrigation" in query
    assert "soybean" in query
    assert "vegetative" in query
    assert "loam" in query
    assert "drip" in query
    assert "soil moisture 40 percent" in query
    assert "forecast rainfall 12 mm" in query


@pytest.mark.parametrize(
    "question",
    (
        "What are the stages of sugarcane?",
        "Why are my crop leaves yellow?",
        "Which crop suits black soil?",
        "When should I apply fertilizer?",
        "What causes leaf spots?",
    ),
)
def test_broad_agriculture_questions_are_routed_to_knowledge(question: str) -> None:
    assert (
        conversation_service.detect_intent(question) == conversation_service.WeatherIntent.UNKNOWN
        or conversation_service._is_agricultural_question(question)
    )


@pytest.mark.parametrize(
    "question",
    (
        "Hello!",
        "What can you do?",
        "How do airplanes fly?",
        "What is the capital of France?",
    ),
)
def test_clearly_general_question_skips_agricultural_rag(
    question: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeSession:
        def __init__(self) -> None:
            self.items: list[object] = []

        def add(self, item: object) -> None:
            self.items.append(item)

        def flush(self) -> None:
            for item in self.items:
                if isinstance(item, (Conversation, Message)) and item.id is None:
                    item.id = uuid4()

    class UnexpectedPipeline:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            raise AssertionError("General questions must not use the agricultural pipeline")

    class FakeGemini:
        def __init__(self, _settings: object) -> None:
            pass

        def respond(self, _question: str, _language: str, _context: str) -> str:
            return "General answer."

    monkeypatch.setattr(conversation_service, "AgriculturalChatPipeline", UnexpectedPipeline)
    monkeypatch.setattr(
        conversation_service,
        "_retrieval_service",
        lambda _session: (_ for _ in ()).throw(
            AssertionError("General questions must not initialize RAG")
        ),
    )
    monkeypatch.setattr(conversation_service, "GeminiChatService", FakeGemini)
    monkeypatch.setattr(conversation_service.WeatherTool, "run", lambda *_args: None)

    _conversation, message, intent, result = conversation_service.handle_message(
        FakeSession(),
        USER_ID,
        ConversationMessageRequest(content=question, language="en"),
    )

    assert intent is conversation_service.WeatherIntent.UNKNOWN
    assert message.content == "General answer."
    assert result is None


def test_general_message_skips_weather_farm_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeSession:
        def __init__(self) -> None:
            self.items: list[object] = []

        def add(self, item: object) -> None:
            self.items.append(item)

        def flush(self) -> None:
            for item in self.items:
                if isinstance(item, (Conversation, Message)) and item.id is None:
                    item.id = uuid4()

    class FakeGemini:
        def __init__(self, *_args: object) -> None:
            pass

        def respond(self, *_args: object) -> str:
            return "Hello."

    def unexpected_weather(*_args: object) -> None:
        raise AssertionError("General chat must not perform a weather farm lookup")

    monkeypatch.setattr(conversation_service, "GeminiChatService", FakeGemini)
    monkeypatch.setattr(conversation_service.WeatherTool, "run", unexpected_weather)

    _conversation, message, _intent, result = conversation_service.handle_message(
        FakeSession(),
        USER_ID,
        ConversationMessageRequest(content="Hello", language="en"),
    )

    assert message.content == "Hello."
    assert result is None


def test_general_agriculture_question_without_farm_uses_rag_and_returns_citations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = InMemoryChunkRepository()
    DocumentIngestionService(
        repository, HashEmbeddingProvider(), {"ICAR Sugarcane Breeding Institute"}
    ).ingest(
        b"Sugarcane has germination, tillering, grand growth, and maturity stages.",
        "text/plain",
        SourceMetadata(
            "icar-sugarcane-stages",
            "Sugarcane Production Guide",
            "ICAR Sugarcane Breeding Institute",
            source_uri="https://example.org/sugarcane-guide",
            language="en",
            document_type="crop-guide",
            trusted=True,
        ),
    )
    retrieval = RetrievalService(repository, HashEmbeddingProvider())
    gemini_context: list[str] = []

    class FakeSession:
        def __init__(self) -> None:
            self.items: list[object] = []

        def add(self, item: object) -> None:
            self.items.append(item)

        def flush(self) -> None:
            for item in self.items:
                if isinstance(item, (Conversation, Message)) and item.id is None:
                    item.id = uuid4()

    class NoFarmPipeline:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def answer(self, *_args: object, **_kwargs: object) -> None:
            raise ValueError("No owned farm is available")

    class FakeGemini:
        def __init__(self, _settings: object) -> None:
            pass

        def respond(self, _question: str, _language: str, context: str) -> str:
            gemini_context.append(context)
            return "Sugarcane grows through several stages."

    monkeypatch.setattr(conversation_service, "AgriculturalChatPipeline", NoFarmPipeline)
    monkeypatch.setattr(conversation_service, "_retrieval_service", lambda _session: retrieval)
    monkeypatch.setattr(conversation_service, "GeminiChatService", FakeGemini)
    monkeypatch.setattr(conversation_service.WeatherTool, "run", lambda *_args: None)

    conversation, message, intent, result = conversation_service.handle_message(
        FakeSession(),
        USER_ID,
        ConversationMessageRequest(content="What are the stages of sugarcane?", language="en"),
    )

    assert conversation.id is not None
    assert intent is conversation_service.WeatherIntent.UNKNOWN
    assert message.content == "Sugarcane grows through several stages."
    assert "Sugarcane Production Guide" in gemini_context[0]
    assert result.citations[0]["publisher"] == "ICAR Sugarcane Breeding Institute"
    response_metadata = WeatherMetadata(
        intent="UNKNOWN", knowledge_sources=result.citations
    ).model_dump(by_alias=True)
    assert response_metadata["knowledgeSources"][0]["source_id"] == "icar-sugarcane-stages"


def test_general_agriculture_question_without_sources_still_uses_gemini(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeSession:
        def __init__(self) -> None:
            self.items: list[object] = []

        def add(self, item: object) -> None:
            self.items.append(item)

        def flush(self) -> None:
            for item in self.items:
                if isinstance(item, (Conversation, Message)) and item.id is None:
                    item.id = uuid4()

    class NoFarmPipeline:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def answer(self, *_args: object, **_kwargs: object) -> None:
            raise ValueError("No owned farm is available")

    class FakeGemini:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def respond(self, question: str, language: str, context: str) -> str:
            assert question == "What are the stages of sugarcane?"
            assert language == "en"
            assert "No verified agricultural source excerpts" in context
            return "General information: sugarcane growth stages vary by variety and conditions."

    monkeypatch.setattr(conversation_service, "AgriculturalChatPipeline", NoFarmPipeline)
    monkeypatch.setattr(
        conversation_service,
        "_retrieval_service",
        lambda _session: RetrievalService(InMemoryChunkRepository(), HashEmbeddingProvider()),
    )
    monkeypatch.setattr(conversation_service, "GeminiChatService", FakeGemini)
    monkeypatch.setattr(conversation_service.WeatherTool, "run", lambda *_args: None)

    _conversation, message, _intent, result = conversation_service.handle_message(
        FakeSession(),
        USER_ID,
        ConversationMessageRequest(content="What are the stages of sugarcane?", language="en"),
    )

    assert "General information:" in message.content
    assert result.citations == []


def test_irrigation_chat_uses_deterministic_text_and_persists_without_llm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    farmer = FarmerContext(
        FARM_ID,
        "Green Farm",
        "Pune, Maharashtra",
        "Black Soil",
        "Drip",
        None,
        "Sugarcane",
        "tillering",
        100,
        farmer_crop_id=uuid4(),
        region="Maharashtra",
    )
    decision = Decision(
        DecisionType.IRRIGATION,
        DecisionValue.NEEDS_INPUT,
        RiskLevel.UNKNOWN,
        0,
        ("A Maharashtra schedule needs review.",),
        metadata={"applicable_crop_stage": "tillering", "missing_inputs": ["growth_stage"]},
        explanations={
            "en": "NEEDS_INPUT: The profile needs review.",
            "mr": "अधिक माहिती आवश्यक: नियमाची पडताळणी आवश्यक आहे.",
        },
    )
    pipeline_result = AgriculturalPipelineResult(
        ExtractedEntities(
            "Pune, Maharashtra", "Sugarcane", "tillering", DecisionType.IRRIGATION, True
        ),
        farmer,
        WeatherContext(None, None, None, None, None),
        decision,
        (),
        "अधिक माहिती आवश्यक: नियमाची पडताळणी आवश्यक आहे.",
        datetime.now(UTC),
    )

    class FakeSession:
        def __init__(self) -> None:
            self.items: list[object] = []

        def add(self, item: object) -> None:
            self.items.append(item)

        def scalar(self, _statement: object) -> None:
            return None

        def flush(self) -> None:
            for item in self.items:
                if isinstance(item, (Conversation, Message)) and item.id is None:
                    item.id = uuid4()

    class Pipeline:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def answer(self, *_args: object, **_kwargs: object) -> AgriculturalPipelineResult:
            return pipeline_result

    class UnexpectedGemini:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            raise AssertionError("Irrigation decisions must not be rewritten by an LLM")

    session = FakeSession()
    monkeypatch.setattr(conversation_service, "AgriculturalChatPipeline", Pipeline)
    monkeypatch.setattr(conversation_service, "_retrieval_service", lambda _session: object())
    monkeypatch.setattr(conversation_service, "GeminiChatService", UnexpectedGemini)

    _conversation, message, _intent, result = conversation_service.handle_message(
        session,
        USER_ID,
        ConversationMessageRequest(
            content="Should I irrigate my sugarcane?", language="mr", farm_id=FARM_ID
        ),
    )

    assert message.content == pipeline_result.explanation
    assert result is pipeline_result
    assert any(getattr(item, "recommendation_type", None) == "irrigation" for item in session.items)


def test_conversation_route_returns_service_unavailable_for_database_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeSession:
        rolled_back = False

        def rollback(self) -> None:
            self.rolled_back = True

    session = FakeSession()

    def fail_with_database_error(*_args: object, **_kwargs: object) -> None:
        raise SQLAlchemyError("database unavailable")

    monkeypatch.setattr(conversation_route, "handle_message", fail_with_database_error)

    with pytest.raises(HTTPException) as error:
        conversation_route.send_message(
            ConversationMessageRequest(content="What are sugarcane stages?", language="en"),
            User(
                id=USER_ID,
                email="farmer@example.com",
                password_hash="unused",
                display_name="Farmer",
                is_active=True,
            ),
            session,
            SimpleNamespace(
                app=SimpleNamespace(
                    state=SimpleNamespace(
                        gemini_http_client=object(), embedding_http_client=object()
                    )
                )
            ),
        )

    assert error.value.status_code == 503
    assert session.rolled_back


def test_conversation_route_serializes_general_agriculture_citations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = User(
        id=USER_ID,
        email="farmer@example.com",
        password_hash="unused",
        display_name="Farmer",
        is_active=True,
    )
    conversation = Conversation(id=uuid4(), user_id=USER_ID, language="en")
    message = Message(
        id=uuid4(),
        conversation_id=conversation.id,
        role=MessageRole.ASSISTANT,
        content="Sugarcane has several growth stages.",
    )
    citations = [
        {
            "source_id": "icar-sugarcane-stages",
            "title": "Sugarcane Production Guide",
            "publisher": "ICAR Sugarcane Breeding Institute",
            "source_uri": "https://example.org/sugarcane-guide",
        }
    ]

    class FakeSession:
        def commit(self) -> None:
            pass

        def refresh(self, _message: Message) -> None:
            pass

    monkeypatch.setattr(
        conversation_route,
        "handle_message",
        lambda *_args, **_kwargs: (
            conversation,
            message,
            conversation_service.WeatherIntent.UNKNOWN,
            AgriculturalKnowledgeResult(citations),
        ),
    )

    response = conversation_route.send_message(
        ConversationMessageRequest(content="What are sugarcane stages?", language="en"),
        user,
        FakeSession(),
        SimpleNamespace(
            app=SimpleNamespace(
                state=SimpleNamespace(gemini_http_client=object(), embedding_http_client=object())
            )
        ),
    )

    assert response.message.metadata is not None
    assert response.message.metadata.knowledge_sources == citations
    assert response.message.metadata.farm_id is None
