"""Gemini-powered farming schedule generation and task persistence."""

import re
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, joinedload

from app.conversation.gemini import GeminiChatService
from app.domain.models import (
    Farm,
    FarmerCrop,
    FarmingSchedule,
    FarmingTask,
    FarmingTaskPriority,
    FarmingTaskStatus,
)
from app.rag.retrieval import RetrievalService
from app.schemas.farming_tasks import (
    FarmingScheduleResponse,
    FarmingTaskListResponse,
    FarmingTaskResponse,
    FarmingTaskUpdate,
    GeneratedFarmingSchedule,
)
from app.weather.providers import WeatherProviderError
from app.weather.service import WeatherService
from app.weather.types import NormalizedWeather

_EXACT_QUANTITY_PATTERN = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:kg|g|mg|ml|l|litre|liter|litres|liters|ppm)\b"
    r"|(?:dose|dosage|application rate)\s*(?:of|:)?\s*\d",
    re.IGNORECASE,
)
_SOURCE_URL_PATTERN = re.compile(r"https?://", re.IGNORECASE)


class InvalidGeneratedScheduleError(ValueError):
    """Raised when Gemini output cannot be safely persisted."""


def validate_generated_schedule(
    payload: object,
    *,
    available_source_ids: set[str],
    today: date,
) -> GeneratedFarmingSchedule:
    """Validate Gemini JSON and reject unsafe or fabricated source claims."""
    try:
        schedule = GeneratedFarmingSchedule.model_validate(payload)
    except ValueError as error:
        raise InvalidGeneratedScheduleError("Gemini returned an invalid schedule.") from error

    latest_date = today + timedelta(days=365)
    for task in schedule.tasks:
        if task.suggested_date < today or task.suggested_date > latest_date:
            raise InvalidGeneratedScheduleError(
                "Gemini suggested a task date outside the supported planning horizon."
            )
        if task.source_supported and not task.source_ids:
            raise InvalidGeneratedScheduleError(
                "A source-supported task must include exact source IDs."
            )
        if not task.source_supported and task.source_ids:
            raise InvalidGeneratedScheduleError(
                "AI suggestions cannot include source IDs without source support."
            )
        if not set(task.source_ids).issubset(available_source_ids):
            raise InvalidGeneratedScheduleError(
                "Gemini referenced a source ID that was not retrieved."
            )
        text = f"{task.name}\n{task.description}\n{task.frequency}"
        if _EXACT_QUANTITY_PATTERN.search(text) or _SOURCE_URL_PATTERN.search(text):
            raise InvalidGeneratedScheduleError(
                "Gemini included an unsupported quantity or citation in a task."
            )
    return schedule


def generate_farming_schedule(
    session: Session,
    *,
    user_id: UUID,
    farm: Farm,
    crop: FarmerCrop | None,
    gemini: GeminiChatService,
    retrieval: RetrievalService | None,
    weather_service: WeatherService | None,
    generation_model: str,
    language: str,
    now: datetime | None = None,
) -> FarmingScheduleResponse:
    """Generate, validate, and atomically replace one farm's active schedule."""
    current_time = now or datetime.now(UTC)
    context, source_documents = _planner_context(
        farm,
        crop,
        retrieval=retrieval,
        weather_service=weather_service,
    )
    available_source_ids = {
        str(document["source_id"])
        for document in source_documents
        if document.get("source_id")
    }
    generated = gemini.generate_farming_schedule(context, language)
    schedule_output = validate_generated_schedule(
        generated,
        available_source_ids=available_source_ids,
        today=current_time.date(),
    )
    return replace_farming_schedule(
        session,
        user_id=user_id,
        farm=farm,
        crop=crop,
        output=schedule_output,
        source_documents=source_documents,
        context_summary=context,
        generation_model=generation_model,
        generated_at=current_time,
    )


def replace_farming_schedule(
    session: Session,
    *,
    user_id: UUID,
    farm: Farm,
    crop: FarmerCrop | None,
    output: GeneratedFarmingSchedule,
    source_documents: list[dict[str, object]],
    context_summary: dict[str, object],
    generation_model: str,
    generated_at: datetime,
) -> FarmingScheduleResponse:
    """Replace the single schedule for a farm, preventing duplicate schedules."""
    schedule = session.scalar(
        select(FarmingSchedule).where(
            FarmingSchedule.user_id == user_id,
            FarmingSchedule.farm_id == farm.id,
        )
    )
    if schedule is None:
        schedule = FarmingSchedule(
            user_id=user_id,
            farm_id=farm.id,
            farmer_crop_id=crop.id if crop else None,
            generation_model=generation_model,
            summary=output.summary,
            source_documents=source_documents,
            context_summary=context_summary,
            generated_at=generated_at,
        )
        session.add(schedule)
        session.flush()
    else:
        existing_tasks = session.scalars(
            select(FarmingTask).where(FarmingTask.schedule_id == schedule.id)
        ).all()
        for task in existing_tasks:
            session.delete(task)
        schedule.farmer_crop_id = crop.id if crop else None
        schedule.generation_model = generation_model
        schedule.summary = output.summary
        schedule.source_documents = source_documents
        schedule.context_summary = context_summary
        schedule.generated_at = generated_at

    tasks = [
        FarmingTask(
            schedule_id=schedule.id,
            user_id=user_id,
            farm_id=farm.id,
            farmer_crop_id=crop.id if crop else None,
            name=task.name,
            description=task.description,
            suggested_date=task.suggested_date,
            frequency=task.frequency,
            priority=FarmingTaskPriority(task.priority),
            status=FarmingTaskStatus.PENDING,
            source_supported=task.source_supported,
            source_ids=task.source_ids,
        )
        for task in output.tasks
    ]
    session.add_all(tasks)
    session.flush()
    return _schedule_response(schedule, farm, crop, tasks)


def list_farming_tasks(
    session: Session,
    *,
    user_id: UUID,
    farm_id: UUID,
) -> FarmingTaskListResponse:
    schedule = session.scalar(
        select(FarmingSchedule).where(
            FarmingSchedule.user_id == user_id,
            FarmingSchedule.farm_id == farm_id,
        )
    )
    if schedule is None:
        return FarmingTaskListResponse(schedule=None, tasks=[])
    tasks = session.scalars(
        select(FarmingTask)
        .where(
            FarmingTask.user_id == user_id,
            FarmingTask.farm_id == farm_id,
            FarmingTask.schedule_id == schedule.id,
        )
        .order_by(FarmingTask.suggested_date, FarmingTask.created_at)
    ).all()
    farm = session.scalar(select(Farm).where(Farm.id == farm_id, Farm.owner_id == user_id))
    crop = session.scalar(
        select(FarmerCrop)
        .options(joinedload(FarmerCrop.crop))
        .where(
            FarmerCrop.id == schedule.farmer_crop_id,
            FarmerCrop.farmer_id == user_id,
            FarmerCrop.farm_id == farm_id,
        )
    ) if schedule.farmer_crop_id else None
    if farm is None:
        return FarmingTaskListResponse(schedule=None, tasks=[])
    response = _schedule_response(schedule, farm, crop, tasks)
    return FarmingTaskListResponse(schedule=response, tasks=response.tasks)


def update_farming_task(
    session: Session,
    task: FarmingTask,
    changes: FarmingTaskUpdate,
    *,
    now: datetime,
) -> FarmingTaskResponse:
    values = changes.model_dump(exclude_unset=True)
    status = values.get("status")
    if status is not None:
        values["status"] = FarmingTaskStatus(status)
        task.completed_at = now if status == "completed" else None
    if "priority" in values:
        values["priority"] = FarmingTaskPriority(values["priority"])
    for field, value in values.items():
        setattr(task, field, value)
    session.flush()
    return FarmingTaskResponse.model_validate(task)


def get_owned_farming_task(
    session: Session,
    *,
    user_id: UUID,
    task_id: UUID,
) -> FarmingTask | None:
    return session.scalar(
        select(FarmingTask).where(
            FarmingTask.id == task_id,
            FarmingTask.user_id == user_id,
        )
    )


def _planner_context(
    farm: Farm,
    crop: FarmerCrop | None,
    *,
    retrieval: RetrievalService | None,
    weather_service: WeatherService | None,
) -> tuple[dict[str, object], list[dict[str, object]]]:
    context: dict[str, object] = {
        "farm": {
            "name": farm.name,
            "location_name": farm.location_name,
            "region": farm.region,
            "latitude": float(farm.latitude),
            "longitude": float(farm.longitude),
            "soil_type": farm.soil_type,
            "irrigation_method": farm.irrigation_type,
            "irrigation_layout": farm.irrigation_layout,
            "area_hectares": float(farm.area_hectares) if farm.area_hectares else None,
        },
        "crop": {
            "name": crop.crop.name if crop else None,
            "variety": crop.variety if crop else None,
            "planting_date": crop.planted_at.isoformat() if crop and crop.planted_at else None,
            "growth_stage": crop.growth_stage if crop else None,
            "crop_age_days": (
                (datetime.now(UTC).date() - crop.planted_at).days
                if crop and crop.planted_at
                else None
            ),
            "last_irrigated_at": (
                crop.last_irrigated_at.isoformat() if crop and crop.last_irrigated_at else None
            ),
        },
        "weather": None,
        "rag": {"available": False, "excerpts": []},
    }

    if weather_service is not None:
        try:
            weather = weather_service.get_weather(farm)
            context["weather"] = _weather_context(weather)
        except (WeatherProviderError, SQLAlchemyError, RuntimeError):
            context["weather"] = {"available": False, "message": "Weather context unavailable."}

    source_documents: list[dict[str, object]] = []
    if retrieval is not None:
        query = _retrieval_query(farm, crop)
        try:
            results = retrieval.retrieve(query, limit=5)
            source_documents = RetrievalService.source_documents(results)
            context["rag"] = {
                "available": bool(results),
                "excerpts": RetrievalService.context(results),
            }
        except (SQLAlchemyError, RuntimeError, ValueError):
            context["rag"] = {
                "available": False,
                "message": "Retrieved agricultural context unavailable.",
            }
    return context, source_documents


def _weather_context(weather: NormalizedWeather) -> dict[str, object]:
    return {
        "available": True,
        "provider": weather.provider,
        "fetched_at": weather.fetched_at.isoformat(),
        "current": {
            "temperature_celsius": weather.current.temperature_celsius,
            "humidity_percent": weather.current.humidity_percent,
            "rainfall_mm": weather.current.rainfall_mm,
            "wind_speed_kph": weather.current.wind_speed_kph,
            "condition": weather.current.condition,
        } if weather.current else None,
        "daily": [
            {
                "forecast_for": item.forecast_for.isoformat(),
                "temperature_min_celsius": item.temperature_min_celsius,
                "temperature_max_celsius": item.temperature_max_celsius,
                "precipitation_mm": item.precipitation_mm,
                "rain_probability_percent": item.rain_probability_percent,
                "condition": item.condition,
            }
            for item in weather.daily
        ],
    }


def _retrieval_query(farm: Farm, crop: FarmerCrop | None) -> str:
    parts = [
        "personalized farming schedule",
        farm.location_name or farm.region or "farm location",
        farm.soil_type or "soil",
        farm.irrigation_type or "irrigation",
    ]
    if crop:
        parts.extend(
            [
                crop.crop.name,
                crop.variety or "",
                crop.growth_stage or "",
            ]
        )
    return " ".join(part for part in parts if part)


def _schedule_response(
    schedule: FarmingSchedule,
    farm: Farm,
    crop: FarmerCrop | None,
    tasks: list[FarmingTask],
) -> FarmingScheduleResponse:
    return FarmingScheduleResponse(
        id=schedule.id,
        farm_id=farm.id,
        farm_name=farm.name,
        farmer_crop_id=crop.id if crop else None,
        crop_name=crop.crop.name if crop else None,
        generation_model=schedule.generation_model,
        summary=schedule.summary,
        source_documents=schedule.source_documents,
        generated_at=schedule.generated_at,
        tasks=[FarmingTaskResponse.model_validate(task) for task in tasks],
    )
