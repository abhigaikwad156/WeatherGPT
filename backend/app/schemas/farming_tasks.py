"""Schemas for Gemini-generated farming schedules and editable tasks."""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class GeneratedFarmingTask(BaseModel):
    name: str = Field(min_length=3, max_length=120)
    description: str = Field(min_length=10, max_length=1_000)
    suggested_date: date
    frequency: str = Field(min_length=3, max_length=80)
    priority: Literal["low", "medium", "high"]
    source_supported: bool = False
    source_ids: list[str] = Field(default_factory=list, max_length=5)

    model_config = ConfigDict(extra="forbid")

    @field_validator("name", "description", "frequency")
    @classmethod
    def normalize_text(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if not normalized:
            raise ValueError("Text fields must not be blank")
        return normalized

    @field_validator("source_ids")
    @classmethod
    def normalize_source_ids(cls, values: list[str]) -> list[str]:
        normalized = []
        for value in values:
            source_id = value.strip()
            if source_id and source_id not in normalized:
                normalized.append(source_id)
        return normalized


class FarmingTaskProposal(GeneratedFarmingTask):
    reason: str = Field(min_length=10, max_length=500)

    model_config = ConfigDict(extra="forbid")


class FarmingAgentRequest(BaseModel):
    farm_id: UUID
    request: str = Field(min_length=3, max_length=2_000)

    model_config = ConfigDict(extra="forbid")


class FarmingAgentApproval(BaseModel):
    farm_id: UUID
    summary: str = Field(min_length=10, max_length=500)
    tasks: list[FarmingTaskProposal] = Field(min_length=1, max_length=20)

    model_config = ConfigDict(extra="forbid")


class FarmingAgentEvent(BaseModel):
    type: Literal["tool_call", "tool_result", "status"]
    name: str
    detail: str = Field(max_length=500)


class FarmingAgentResponse(BaseModel):
    status: Literal["awaiting_approval", "completed"]
    summary: str
    tasks: list[FarmingTaskProposal]
    events: list[FarmingAgentEvent]
    iterations: int = Field(ge=1, le=8)
    schedule: "FarmingScheduleResponse | None" = None


class GeneratedFarmingSchedule(BaseModel):
    summary: str = Field(min_length=10, max_length=500)
    tasks: list[GeneratedFarmingTask] = Field(min_length=1, max_length=20)

    model_config = ConfigDict(extra="forbid")

    @field_validator("summary")
    @classmethod
    def normalize_summary(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if not normalized:
            raise ValueError("Schedule summary must not be blank")
        return normalized


class FarmingTaskUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=3, max_length=120)
    description: str | None = Field(default=None, min_length=10, max_length=1_000)
    suggested_date: date | None = None
    frequency: str | None = Field(default=None, min_length=3, max_length=80)
    priority: Literal["low", "medium", "high"] | None = None
    status: Literal["pending", "completed"] | None = None

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def require_change(self) -> "FarmingTaskUpdate":
        if not any(
            value is not None
            for value in (
                self.name,
                self.description,
                self.suggested_date,
                self.frequency,
                self.priority,
                self.status,
            )
        ):
            raise ValueError("At least one task field must be provided")
        return self


class FarmingTaskResponse(BaseModel):
    id: UUID
    schedule_id: UUID = Field(serialization_alias="scheduleId")
    farm_id: UUID = Field(serialization_alias="farmId")
    farmer_crop_id: UUID | None = Field(serialization_alias="farmerCropId")
    name: str
    description: str
    suggested_date: date = Field(serialization_alias="suggestedDate")
    frequency: str
    priority: Literal["low", "medium", "high"]
    status: Literal["pending", "completed"]
    source_supported: bool = Field(serialization_alias="sourceSupported")
    source_ids: list[str] = Field(serialization_alias="sourceIds")
    completed_at: datetime | None = Field(serialization_alias="completedAt")
    created_at: datetime = Field(serialization_alias="createdAt")
    updated_at: datetime = Field(serialization_alias="updatedAt")

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


class FarmingScheduleResponse(BaseModel):
    id: UUID
    farm_id: UUID = Field(serialization_alias="farmId")
    farm_name: str = Field(serialization_alias="farmName")
    farmer_crop_id: UUID | None = Field(serialization_alias="farmerCropId")
    crop_name: str | None = Field(serialization_alias="cropName")
    generation_model: str = Field(serialization_alias="generationModel")
    summary: str
    source_documents: list[dict[str, object]] = Field(serialization_alias="sourceDocuments")
    generated_at: datetime = Field(serialization_alias="generatedAt")
    tasks: list[FarmingTaskResponse]

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


class FarmingTaskListResponse(BaseModel):
    schedule: FarmingScheduleResponse | None
    tasks: list[FarmingTaskResponse]
