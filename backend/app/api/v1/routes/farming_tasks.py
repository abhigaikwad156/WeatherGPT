"""Authenticated Gemini farming schedule endpoints."""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import joinedload

from app.api.dependencies import CurrentUser, DatabaseSession
from app.conversation.gemini import GeminiChatService, GeminiError
from app.core.config import get_settings
from app.domain.models import Farm, FarmerCrop
from app.rag.embeddings import create_embedding_provider
from app.rag.postgres import PgVectorChunkRepository
from app.rag.retrieval import RetrievalService
from app.schemas.farming_tasks import (
    FarmingAgentApproval,
    FarmingAgentRequest,
    FarmingAgentResponse,
    FarmingScheduleResponse,
    FarmingTaskListResponse,
    FarmingTaskResponse,
    FarmingTaskUpdate,
    GeneratedFarmingSchedule,
)
from app.services.farming_agent import FarmingAgentService
from app.services.farming_tasks import (
    InvalidGeneratedScheduleError,
    _planner_context,
    generate_farming_schedule,
    get_owned_farming_task,
    list_farming_tasks,
    replace_farming_schedule,
    update_farming_task,
    validate_generated_schedule,
)
from app.services.profiles import get_owned_farm
from app.weather.factory import build_cache, build_provider
from app.weather.service import WeatherService

router = APIRouter(prefix="/farming-tasks")


@router.get("", response_model=FarmingTaskListResponse)
def read_farming_tasks(
    user: CurrentUser,
    session: DatabaseSession,
    farm_id: Annotated[UUID | None, Query()] = None,
) -> FarmingTaskListResponse:
    farm = _owned_farm(session, user.id, farm_id)
    if farm is None:
        return FarmingTaskListResponse(schedule=None, tasks=[])
    return list_farming_tasks(session, user_id=user.id, farm_id=farm.id)


@router.post("/generate", response_model=FarmingScheduleResponse)
def generate_farming_task_schedule(
    user: CurrentUser,
    session: DatabaseSession,
    farm_id: Annotated[UUID | None, Query()] = None,
) -> FarmingScheduleResponse:
    farm = _owned_farm(session, user.id, farm_id)
    if farm is None:
        raise HTTPException(status_code=404, detail="Farm not found")
    crop = session.scalar(
        select(FarmerCrop)
        .options(joinedload(FarmerCrop.crop))
        .where(
            FarmerCrop.farm_id == farm.id,
            FarmerCrop.farmer_id == user.id,
            FarmerCrop.is_active.is_(True),
        )
        .order_by(FarmerCrop.created_at.desc())
    )
    settings = get_settings()
    try:
        schedule = generate_farming_schedule(
            session,
            user_id=user.id,
            farm=farm,
            crop=crop,
            gemini=GeminiChatService(settings),
            retrieval=_optional_retrieval(session, settings),
            weather_service=_optional_weather(session, settings),
            generation_model=settings.gemini_model,
            language=user.preferred_language,
        )
        session.commit()
        return schedule
    except GeminiError as error:
        session.rollback()
        raise HTTPException(status_code=502, detail=str(error)) from error
    except InvalidGeneratedScheduleError as error:
        session.rollback()
        raise HTTPException(
            status_code=502,
            detail="Gemini generated an invalid farming schedule.",
        ) from error
    except IntegrityError as error:
        session.rollback()
        raise HTTPException(
            status_code=409,
            detail="A farming schedule is already being generated for this farm.",
        ) from error
    except SQLAlchemyError as error:
        session.rollback()
        raise HTTPException(
            status_code=503,
            detail="The database is temporarily unavailable.",
        ) from error


@router.post("/agent", response_model=FarmingAgentResponse)
def run_farming_agent(
    request: FarmingAgentRequest,
    user: CurrentUser,
    session: DatabaseSession,
) -> FarmingAgentResponse:
    farm = _owned_farm(session, user.id, request.farm_id)
    if farm is None:
        raise HTTPException(status_code=404, detail="Farm not found")
    settings = get_settings()
    try:
        result = FarmingAgentService(GeminiChatService(settings)).plan(
            session,
            user_id=user.id,
            farm=farm,
            request=request.request,
            retrieval=_optional_retrieval(session, settings),
            weather_service=_optional_weather(session, settings),
            language=user.preferred_language,
        )
        return result
    except GeminiError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    except (ValueError, SQLAlchemyError) as error:
        session.rollback()
        raise HTTPException(
            status_code=502 if isinstance(error, ValueError) else 503,
            detail=(
                "Gemini returned an invalid farming agent proposal."
                if isinstance(error, ValueError)
                else "The database is temporarily unavailable."
            ),
        ) from error


@router.post("/agent/approve", response_model=FarmingAgentResponse)
def approve_farming_agent_plan(
    approval: FarmingAgentApproval,
    user: CurrentUser,
    session: DatabaseSession,
) -> FarmingAgentResponse:
    farm = _owned_farm(session, user.id, approval.farm_id)
    if farm is None:
        raise HTTPException(status_code=404, detail="Farm not found")
    settings = get_settings()
    crop = session.scalar(
        select(FarmerCrop)
        .options(joinedload(FarmerCrop.crop))
        .where(
            FarmerCrop.farm_id == farm.id,
            FarmerCrop.farmer_id == user.id,
            FarmerCrop.is_active.is_(True),
        )
        .order_by(FarmerCrop.created_at.desc())
    )
    try:
        retrieval = _optional_retrieval(session, settings)
        context, source_documents = _planner_context(
            farm,
            crop,
            retrieval=retrieval,
            weather_service=None,
        )
        generated = GeneratedFarmingSchedule.model_validate(
            {
                "summary": approval.summary,
                "tasks": [task.model_dump(exclude={"reason"}) for task in approval.tasks],
            }
        )
        validate_generated_schedule(
            generated.model_dump(),
            available_source_ids={
                str(document["source_id"])
                for document in source_documents
                if document.get("source_id")
            },
            today=datetime.now(UTC).date(),
        )
        schedule = replace_farming_schedule(
            session,
            user_id=user.id,
            farm=farm,
            crop=crop,
            output=generated,
            source_documents=source_documents,
            context_summary=context,
            generation_model=settings.gemini_model,
            generated_at=datetime.now(UTC),
        )
        session.commit()
        return FarmingAgentResponse(
            status="completed",
            summary=approval.summary,
            tasks=approval.tasks,
            events=[
                {
                    "type": "status",
                    "name": "approval",
                    "detail": "Approved tasks were saved.",
                }
            ],
            iterations=1,
            schedule=schedule,
        )
    except InvalidGeneratedScheduleError as error:
        session.rollback()
        raise HTTPException(status_code=422, detail=str(error)) from error
    except SQLAlchemyError as error:
        session.rollback()
        raise HTTPException(
            status_code=503,
            detail="The database is temporarily unavailable.",
        ) from error


@router.patch("/{task_id}", response_model=FarmingTaskResponse)
def edit_farming_task(
    task_id: UUID,
    changes: FarmingTaskUpdate,
    user: CurrentUser,
    session: DatabaseSession,
) -> FarmingTaskResponse:
    task = get_owned_farming_task(session, user_id=user.id, task_id=task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Farming task not found")
    try:
        response = update_farming_task(
            session,
            task,
            changes,
            now=datetime.now(UTC),
        )
        session.commit()
        return response
    except SQLAlchemyError as error:
        session.rollback()
        raise HTTPException(
            status_code=503,
            detail="The database is temporarily unavailable.",
        ) from error


@router.delete("/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_farming_task(
    task_id: UUID,
    user: CurrentUser,
    session: DatabaseSession,
) -> Response:
    task = get_owned_farming_task(session, user_id=user.id, task_id=task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Farming task not found")
    try:
        session.delete(task)
        session.commit()
    except SQLAlchemyError as error:
        session.rollback()
        raise HTTPException(
            status_code=503,
            detail="The database is temporarily unavailable.",
        ) from error
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _owned_farm(
    session,
    user_id: UUID,
    farm_id: UUID | None,
) -> Farm | None:
    if farm_id is not None:
        return get_owned_farm(session, user_id, farm_id)
    return session.scalar(
        select(Farm).where(Farm.owner_id == user_id).order_by(Farm.created_at).limit(1)
    )


def _optional_retrieval(session, settings) -> RetrievalService | None:
    try:
        repository = PgVectorChunkRepository(session.get_bind())
        embeddings = create_embedding_provider(settings)
        return RetrievalService(repository, embeddings, settings.rag_minimum_score)
    except (SQLAlchemyError, RuntimeError, ValueError):
        return None


def _optional_weather(session, settings) -> WeatherService | None:
    try:
        return WeatherService(session, build_provider(settings), build_cache(settings))
    except (RuntimeError, ValueError):
        return None
