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
    FarmingScheduleResponse,
    FarmingTaskListResponse,
    FarmingTaskResponse,
    FarmingTaskUpdate,
)
from app.services.farming_tasks import (
    InvalidGeneratedScheduleError,
    generate_farming_schedule,
    get_owned_farming_task,
    list_farming_tasks,
    update_farming_task,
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
