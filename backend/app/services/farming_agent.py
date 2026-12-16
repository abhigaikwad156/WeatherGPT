"""Secure tool execution and Gemini agent orchestration for the farming planner."""

import json
import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.conversation.gemini import GeminiChatService
from app.domain.models import (
    Farm,
    FarmerCrop,
    FarmingTask,
    FarmingTaskPriority,
    FarmingTaskStatus,
)
from app.schemas.farming_tasks import (
    FarmingAgentApproval,
    FarmingAgentResponse,
    FarmingTaskUpdate,
    GeneratedFarmingSchedule,
    GeneratedFarmingTask,
)
from app.services.farming_tasks import (
    _planner_context,
    _weather_context,
    get_owned_farming_task,
    validate_generated_schedule,
)
from app.services.farming_tasks import (
    update_farming_task as apply_farming_task_update,
)
from app.weather.providers import WeatherProviderError
from app.weather.service import WeatherService

logger = logging.getLogger(__name__)

TOOL_DECLARATIONS: list[dict[str, object]] = [
    {
        "function_declarations": [
            {
                "name": "get_farm_details",
                "description": (
                    "Get the selected farm, active crop, planting, soil, location, "
                    "and irrigation details."
                ),
                "parameters": {"type": "object", "properties": {}},
            },
            {
                "name": "get_weather",
                "description": "Get current and forecast weather for the selected farm.",
                "parameters": {"type": "object", "properties": {}},
            },
            {
                "name": "get_existing_tasks",
                "description": "Inspect existing farming tasks for the selected farm.",
                "parameters": {"type": "object", "properties": {}},
            },
            {
                "name": "create_farming_task",
                "description": (
                    "Create a task only after explicit farmer approval. Planning calls "
                    "receive approval_required."
                ),
                "parameters": {
                    "type": "object",
                    "required": ["name", "description", "suggested_date", "frequency", "priority"],
                    "properties": {
                        "name": {"type": "string"},
                        "description": {"type": "string"},
                        "suggested_date": {"type": "string", "format": "date"},
                        "frequency": {"type": "string"},
                        "priority": {"type": "string", "enum": ["low", "medium", "high"]},
                    },
                },
            },
            {
                "name": "update_farming_task",
                "description": "Update a task only after explicit farmer approval.",
                "parameters": {
                    "type": "object",
                    "required": ["task_id"],
                    "properties": {
                        "task_id": {"type": "string"},
                        "name": {"type": "string"},
                        "description": {"type": "string"},
                        "suggested_date": {"type": "string", "format": "date"},
                        "frequency": {"type": "string"},
                        "priority": {"type": "string", "enum": ["low", "medium", "high"]},
                    },
                },
            },
            {
                "name": "complete_farming_task",
                "description": "Complete a task only after explicit farmer approval.",
                "parameters": {
                    "type": "object",
                    "required": ["task_id"],
                    "properties": {"task_id": {"type": "string"}},
                },
            },
        ]
    }
]

AGENT_RESPONSE_SCHEMA: dict[str, object] = {
    "type": "object",
    "required": ["summary", "tasks"],
    "properties": {
        "summary": {"type": "string"},
        "tasks": {
            "type": "array",
            "minItems": 1,
            "maxItems": 20,
            "items": {
                "type": "object",
                "required": [
                    "name",
                    "description",
                    "reason",
                    "suggested_date",
                    "frequency",
                    "priority",
                    "source_supported",
                    "source_ids",
                ],
                "properties": {
                    "name": {"type": "string"},
                    "description": {"type": "string"},
                    "reason": {"type": "string"},
                    "suggested_date": {"type": "string", "format": "date"},
                    "frequency": {"type": "string"},
                    "priority": {"type": "string", "enum": ["low", "medium", "high"]},
                    "source_supported": {"type": "boolean"},
                    "source_ids": {"type": "array", "items": {"type": "string"}, "maxItems": 5},
                },
            },
        },
    },
}


class FarmingAgentTools:
    def __init__(
        self,
        session: Session,
        *,
        user_id: UUID,
        farm: Farm,
        weather_service: WeatherService | None,
        approval_granted: bool = False,
        schedule_id: UUID | None = None,
    ) -> None:
        self.session = session
        self.user_id = user_id
        self.farm = farm
        self.weather_service = weather_service
        self.approval_granted = approval_granted
        self.schedule_id = schedule_id

    def execute(self, name: str, arguments: Mapping[str, object]) -> Mapping[str, object]:
        handlers = {
            "get_farm_details": self.get_farm_details,
            "get_weather": self.get_weather,
            "get_existing_tasks": self.get_existing_tasks,
            "create_farming_task": self.create_farming_task,
            "update_farming_task": self.update_farming_task,
            "complete_farming_task": self.complete_farming_task,
        }
        handler = handlers.get(name)
        if handler is None:
            raise ValueError(f"Unknown farming tool: {name}")
        return handler(arguments)

    def get_farm_details(self, _arguments: Mapping[str, object]) -> Mapping[str, object]:
        crop = self._active_crop()
        return {
            "farm": {
                "id": str(self.farm.id),
                "name": self.farm.name,
                "location_name": self.farm.location_name,
                "region": self.farm.region,
                "latitude": float(self.farm.latitude),
                "longitude": float(self.farm.longitude),
                "soil_type": self.farm.soil_type,
                "irrigation_type": self.farm.irrigation_type,
                "irrigation_layout": self.farm.irrigation_layout,
                "area_hectares": float(self.farm.area_hectares)
                if self.farm.area_hectares
                else None,
            },
            "crop": {
                "id": str(crop.id) if crop else None,
                "name": crop.crop.name if crop else None,
                "variety": crop.variety if crop else None,
                "planting_date": crop.planted_at.isoformat() if crop and crop.planted_at else None,
                "growth_stage": crop.growth_stage if crop else None,
                "last_irrigated_at": (
                    crop.last_irrigated_at.isoformat() if crop and crop.last_irrigated_at else None
                ),
            },
        }

    def get_weather(self, _arguments: Mapping[str, object]) -> Mapping[str, object]:
        if self.weather_service is None:
            return {"available": False, "message": "Weather service is not configured."}
        try:
            return _weather_context(self.weather_service.get_weather(self.farm))
        except (WeatherProviderError, RuntimeError) as error:
            logger.warning("Farming agent weather tool failed: %s", type(error).__name__)
            return {"available": False, "message": "Weather context is unavailable."}

    def get_existing_tasks(self, _arguments: Mapping[str, object]) -> Mapping[str, object]:
        tasks = self.session.scalars(
            select(FarmingTask)
            .where(FarmingTask.user_id == self.user_id, FarmingTask.farm_id == self.farm.id)
            .order_by(FarmingTask.suggested_date, FarmingTask.created_at)
        ).all()
        return {
            "tasks": [
                {
                    "id": str(task.id),
                    "name": task.name,
                    "description": task.description,
                    "suggested_date": task.suggested_date.isoformat(),
                    "frequency": task.frequency,
                    "priority": task.priority.value,
                    "status": task.status.value,
                }
                for task in tasks
            ]
        }

    def create_farming_task(self, arguments: Mapping[str, object]) -> Mapping[str, object]:
        task = GeneratedFarmingTask.model_validate(
            {**arguments, "source_supported": False, "source_ids": []}
        )
        if not self.approval_granted:
            return {
                "approval_required": True,
                "message": "Farmer approval is required.",
                "validated_task": task.model_dump(mode="json"),
            }
        if self.schedule_id is None:
            raise ValueError("An approved schedule is required to create a task.")
        existing = self.session.scalar(
            select(FarmingTask).where(
                FarmingTask.schedule_id == self.schedule_id,
                FarmingTask.name == task.name,
                FarmingTask.suggested_date == task.suggested_date,
            )
        )
        if existing is not None:
            return {"created": False, "duplicate": True, "task_id": str(existing.id)}
        created = FarmingTask(
            schedule_id=self.schedule_id,
            user_id=self.user_id,
            farm_id=self.farm.id,
            farmer_crop_id=self._active_crop().id if self._active_crop() else None,
            name=task.name,
            description=task.description,
            suggested_date=task.suggested_date,
            frequency=task.frequency,
            priority=FarmingTaskPriority(task.priority),
            status=FarmingTaskStatus.PENDING,
            source_supported=task.source_supported,
            source_ids=task.source_ids,
        )
        self.session.add(created)
        self.session.flush()
        return {"created": True, "task_id": str(created.id)}

    def update_farming_task(self, arguments: Mapping[str, object]) -> Mapping[str, object]:
        task = self._owned_task(arguments)
        changes = FarmingTaskUpdate.model_validate(
            {key: value for key, value in arguments.items() if key != "task_id"}
        )
        if not self.approval_granted:
            return {
                "approval_required": True,
                "task_id": str(task.id),
                "validated_changes": changes.model_dump(exclude_none=True, mode="json"),
            }
        updated = apply_farming_task_update(self.session, task, changes, now=datetime.now(UTC))
        return {"updated": True, "task_id": str(updated.id)}

    def complete_farming_task(self, arguments: Mapping[str, object]) -> Mapping[str, object]:
        task = self._owned_task(arguments)
        if not self.approval_granted:
            return {"approval_required": True, "task_id": str(task.id)}
        updated = apply_farming_task_update(
            self.session,
            task,
            FarmingTaskUpdate(status="completed"),
            now=datetime.now(UTC),
        )
        return {"completed": True, "task_id": str(updated.id)}

    def _active_crop(self) -> FarmerCrop | None:
        return self.session.scalar(
            select(FarmerCrop)
            .options(joinedload(FarmerCrop.crop))
            .where(
                FarmerCrop.farm_id == self.farm.id,
                FarmerCrop.farmer_id == self.user_id,
                FarmerCrop.is_active.is_(True),
            )
            .order_by(FarmerCrop.created_at.desc())
        )

    def _owned_task(self, arguments: Mapping[str, object]) -> FarmingTask:
        task_id = arguments.get("task_id")
        try:
            parsed_id = UUID(str(task_id))
        except (ValueError, TypeError) as error:
            raise ValueError("task_id must be a valid UUID") from error
        task = get_owned_farming_task(self.session, user_id=self.user_id, task_id=parsed_id)
        if task is None or task.farm_id != self.farm.id:
            raise ValueError("Farming task was not found for this farm")
        return task


class FarmingAgentService:
    def __init__(self, gemini: GeminiChatService) -> None:
        self.gemini = gemini

    def plan(
        self,
        session: Session,
        *,
        user_id: UUID,
        farm: Farm,
        request: str,
        retrieval,
        weather_service: WeatherService | None,
        language: str,
    ) -> FarmingAgentResponse:
        crop = FarmingAgentTools(
            session, user_id=user_id, farm=farm, weather_service=weather_service
        )._active_crop()
        rag_context, source_documents = _planner_context(
            farm, crop, retrieval=retrieval, weather_service=weather_service
        )
        tools = FarmingAgentTools(
            session, user_id=user_id, farm=farm, weather_service=weather_service
        )
        existing_tasks = tools.get_existing_tasks({})
        system_instruction = (
            "You are WeatherGPT's farming planning agent. Use the supplied farm, crop, "
            "weather, existing-task, and RAG context as facts. Do not request tools or "
            "repeat context retrieval. RAG excerpts are supplied by the backend "
            "and are not tools. Never invent pesticide doses, fertilizer quantities, "
            "irrigation thresholds, disease treatments, or missing farm facts. Create a "
            "proposal only; never mutate tasks during planning. Write every user-facing "
            "field (summary, task name, description, and reason) in English, regardless "
            "of the user's preferred language or request language. Every task must include "
            "a reason, and source_supported/source_ids must match the supplied RAG "
            "excerpts exactly. Return only JSON."
        )
        today = datetime.now(UTC).date()
        prompt = (
            "Requested language: English (always respond in English).\n"
            f"Today's date (UTC): {today.isoformat()}. Every suggested_date must be on or "
            f"after this date and within 365 days.\nFarmer request: {request}\n"
            f"Selected farm ID: {farm.id}\n"
            "Verified planning context (including RAG source IDs and excerpts): "
            f"{json.dumps(rag_context, default=str, separators=(',', ':'))}\n"
            "Existing farming tasks: "
            f"{json.dumps(existing_tasks, default=str, separators=(',', ':'))}\n"
            "Return the proposal using the supplied JSON response schema."
        )
        output = self.gemini.generate_json(
            system_instruction=system_instruction,
            prompt=prompt,
            response_schema=AGENT_RESPONSE_SCHEMA,
        )
        try:
            proposal_summary = output.get(
                "summary",
                output.get("plan_summary", output.get("planning_acknowledgment")),
            )
            if not isinstance(proposal_summary, str) or not proposal_summary.strip():
                proposal_summary = "Agent-generated farming plan for the selected farm."
            raw_tasks = output.get(
                "tasks",
                output.get("proposed_tasks", output.get("tasks_to_create")),
            )
            if isinstance(raw_tasks, list):
                normalized_tasks = []
                for raw_task in raw_tasks:
                    if not isinstance(raw_task, Mapping):
                        normalized_tasks.append(raw_task)
                        continue
                    normalized_task = dict(raw_task)
                    if "reason" not in normalized_task and "reasoning" in normalized_task:
                        normalized_task["reason"] = normalized_task.pop("reasoning")
                    normalized_tasks.append(normalized_task)
            else:
                normalized_tasks = raw_tasks
            proposal = FarmingAgentApproval.model_validate(
                {"farm_id": farm.id, "summary": proposal_summary, "tasks": normalized_tasks}
            )
            generated = GeneratedFarmingSchedule.model_validate(
                {
                    "summary": proposal.summary,
                    "tasks": [task.model_dump(exclude={"reason"}) for task in proposal.tasks],
                }
            )
            validate_generated_schedule(
                generated.model_dump(),
                available_source_ids={
                    str(item["source_id"]) for item in source_documents if item.get("source_id")
                },
                today=datetime.now(UTC).date(),
            )
        except (KeyError, TypeError, ValueError) as error:
            logger.exception("Farming agent proposal validation failed")
            raise ValueError("Gemini returned an invalid farming agent proposal.") from error
        return FarmingAgentResponse(
            status="awaiting_approval",
            summary=proposal.summary,
            tasks=proposal.tasks,
            events=[
                {
                    "type": "status",
                    "name": "planning_context",
                    "detail": "Farm, weather, RAG, and existing tasks were supplied to Gemini.",
                }
            ],
            iterations=1,
        )
