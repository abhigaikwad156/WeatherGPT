"""Conversational weather API."""

import asyncio
import json
import logging
import time
from threading import Event

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import CurrentUser, DatabaseSession
from app.conversation.agricultural_pipeline import AgriculturalPipelineResult
from app.conversation.gemini import GeminiError
from app.conversation.intents import WeatherIntent
from app.conversation.weather_tool import WeatherResult
from app.domain.models import Conversation, Message
from app.infrastructure.database import SessionLocal
from app.schemas.conversation import (
    AgriculturalMetadata,
    ConversationMessageRequest,
    ConversationMessageResponse,
    ConversationResponse,
    WeatherMetadata,
)
from app.services.conversations import (
    AgriculturalKnowledgeResult,
    ConversationNotFoundError,
    handle_message,
)

router = APIRouter(prefix="/conversations")
logger = logging.getLogger(__name__)


@router.post("/messages", response_model=ConversationResponse, status_code=status.HTTP_201_CREATED)
def send_message(
    request: ConversationMessageRequest,
    user: CurrentUser,
    session: DatabaseSession,
    app_request: Request,
) -> ConversationResponse:
    try:
        conversation, message, intent, result = handle_message(
            session,
            user.id,
            request,
            gemini_client=getattr(app_request.app.state, "gemini_http_client", None),
            embedding_client=getattr(app_request.app.state, "embedding_http_client", None),
            cache_redis_client=getattr(app_request.app.state, "cache_redis_client", None),
            weather_client=getattr(app_request.app.state, "weather_http_client", None),
            weather_redis_client=getattr(app_request.app.state, "weather_redis_client", None),
        )
        session.commit()
        session.refresh(message)
        return _build_response(conversation, message, intent, result)
    except ConversationNotFoundError:
        raise HTTPException(status_code=404, detail="Conversation not found") from None
    except GeminiError as error:
        session.rollback()
        raise HTTPException(status_code=502, detail=str(error)) from error
    except SQLAlchemyError as error:
        session.rollback()
        raise HTTPException(
            status_code=503, detail="The database is temporarily unavailable."
        ) from error


@router.post("/messages/stream")
async def stream_message(
    request: ConversationMessageRequest,
    user: CurrentUser,
    app_request: Request,
) -> StreamingResponse:
    started = time.perf_counter()
    queue: asyncio.Queue[tuple[str, object]] = asyncio.Queue()
    loop = asyncio.get_running_loop()
    disconnected = Event()
    first_token_at: float | None = None

    def publish(event_name: str, payload: object) -> None:
        if not disconnected.is_set():
            loop.call_soon_threadsafe(queue.put_nowait, (event_name, payload))

    def generate() -> None:
        nonlocal first_token_at
        session = SessionLocal()
        try:

            def on_token(text: str) -> None:
                nonlocal first_token_at
                if disconnected.is_set():
                    raise RuntimeError("Chat client disconnected")
                if first_token_at is None:
                    first_token_at = time.perf_counter()
                    logger.info(
                        "chat time_to_first_token_ms=%d",
                        round((first_token_at - started) * 1000),
                    )
                publish("token", {"text": text})

            conversation, message, intent, result = handle_message(
                session,
                user.id,
                request,
                gemini_client=getattr(app_request.app.state, "gemini_http_client", None),
                embedding_client=getattr(app_request.app.state, "embedding_http_client", None),
                cache_redis_client=getattr(app_request.app.state, "cache_redis_client", None),
                weather_client=getattr(app_request.app.state, "weather_http_client", None),
                weather_redis_client=getattr(app_request.app.state, "weather_redis_client", None),
                stream_callback=on_token,
            )
            if disconnected.is_set():
                session.rollback()
                return
            session.commit()
            session.refresh(message)
            response = _build_response(conversation, message, intent, result)
            publish("complete", response.model_dump(by_alias=True, mode="json"))
        except ConversationNotFoundError:
            session.rollback()
            publish("error", {"detail": "Conversation not found", "status": 404})
        except GeminiError as error:
            session.rollback()
            publish("error", {"detail": str(error), "status": 502})
        except SQLAlchemyError as error:
            session.rollback()
            logger.warning("Chat stream database failure error_type=%s", type(error).__name__)
            publish(
                "error",
                {"detail": "The database is temporarily unavailable.", "status": 503},
            )
        except Exception as error:
            session.rollback()
            logger.error("Chat stream failed error_type=%s", type(error).__name__)
            publish("error", {"detail": "Unable to complete the chat response.", "status": 500})
        finally:
            session.close()

    async def stream_events():
        task = asyncio.create_task(run_in_threadpool(generate))
        try:
            while True:
                try:
                    event_name, payload = await asyncio.wait_for(queue.get(), timeout=0.25)
                except TimeoutError:
                    if await app_request.is_disconnected():
                        disconnected.set()
                        return
                    if task.done():
                        return
                    continue
                yield (
                    f"event: {event_name}\n"
                    f"data: {json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}\n\n"
                )
                if event_name in {"complete", "error"}:
                    await task
                    return
        finally:
            if not task.done():
                disconnected.set()

    return StreamingResponse(
        stream_events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _build_response(
    conversation: Conversation,
    message: Message,
    intent: WeatherIntent,
    result: AgriculturalPipelineResult | AgriculturalKnowledgeResult | WeatherResult | None,
) -> ConversationResponse:
    agricultural_result = result if isinstance(result, AgriculturalPipelineResult) else None
    knowledge_result = result if isinstance(result, AgriculturalKnowledgeResult) else None
    weather_result = result if not agricultural_result and not knowledge_result else None
    agricultural = None
    if agricultural_result is not None:
        agricultural = AgriculturalMetadata(
            decision_type=agricultural_result.decision.decision_type.value,
            decision=agricultural_result.decision.decision.value,
            risk_level=agricultural_result.decision.risk_level.value,
            confidence=agricultural_result.decision.confidence,
            reasons=list(agricultural_result.decision.reasons),
            deterministic=agricultural_result.decision.deterministic,
            citations=agricultural_result.citations,
            source=agricultural_result.decision.metadata.get("source"),
            evidence=agricultural_result.decision.metadata.get("evidence", []),
            explanations=agricultural_result.decision.explanations,
            data_basis=agricultural_result.decision.metadata.get("data_basis"),
            weather_limitations=agricultural_result.decision.metadata.get(
                "weather_limitations", []
            ),
            schedule_interval_days=agricultural_result.decision.metadata.get(
                "schedule_interval_days"
            ),
            applicable_crop_stage=agricultural_result.decision.metadata.get(
                "applicable_crop_stage"
            ),
            crop_age_days=agricultural_result.decision.metadata.get("crop_age_days"),
            missing_inputs=agricultural_result.decision.metadata.get("missing_inputs", []),
        )
    metadata = WeatherMetadata(
        intent=intent.value,
        farm_id=(
            agricultural_result.farmer.farm_id
            if agricultural_result
            else weather_result.farm_id
            if weather_result
            else None
        ),
        farm_name=(
            agricultural_result.farmer.farm_name
            if agricultural_result
            else weather_result.farm_name
            if weather_result
            else None
        ),
        current=weather_result.current if weather_result else None,
        forecast=weather_result.forecast if weather_result else None,
        rainfall_mm=weather_result.rainfall_mm if weather_result else None,
        alerts=weather_result.alerts if weather_result else None,
        source=weather_result.source if weather_result else None,
        weather_stale=weather_result.weather_stale if weather_result else False,
        weather_updated_at=weather_result.weather_updated_at if weather_result else None,
        agricultural=agricultural,
        knowledge_sources=(
            agricultural_result.citations
            if agricultural_result
            else knowledge_result.citations
            if knowledge_result
            else []
        ),
    )
    return ConversationResponse(
        conversation_id=conversation.id,
        message=ConversationMessageResponse(
            id=message.id,
            role=message.role.value,
            content=message.content,
            created_at=message.created_at,
            metadata=metadata,
        ),
    )
