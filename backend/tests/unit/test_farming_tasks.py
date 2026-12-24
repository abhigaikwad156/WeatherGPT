from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.api.dependencies import get_current_user, get_db_session
from app.api.v1.routes import farming_tasks as route
from app.domain.models import (
    Crop,
    Farm,
    FarmerCrop,
    FarmingSchedule,
    FarmingTask,
    User,
)
from app.main import create_app
from app.schemas.farming_tasks import (
    GeneratedFarmingSchedule,
)
from app.services.farming_tasks import (
    InvalidGeneratedScheduleError,
    replace_farming_schedule,
    validate_generated_schedule,
)


def _farm(owner_id) -> Farm:
    return Farm(
        id=uuid4(),
        owner_id=owner_id,
        name="Owned farm",
        latitude=Decimal("18.5"),
        longitude=Decimal("73.8"),
        location="POINT(73.8 18.5)",
    )


def _crop(user_id, farm: Farm) -> FarmerCrop:
    crop = Crop(id=uuid4(), name="Wheat")
    return FarmerCrop(
        id=uuid4(),
        farmer_id=user_id,
        farm_id=farm.id,
        crop_id=crop.id,
        crop=crop,
        planted_at=date(2026, 10, 1),
        is_active=True,
    )


def _generated_schedule() -> GeneratedFarmingSchedule:
    return GeneratedFarmingSchedule.model_validate(
        {
            "summary": "A personalized schedule for the current crop stage.",
            "tasks": [
                {
                    "name": "Inspect the field",
                    "description": (
                        "Check the crop and soil before choosing the next field activity."
                    ),
                    "suggested_date": "2026-12-15",
                    "frequency": "once",
                    "priority": "medium",
                    "source_supported": False,
                    "source_ids": [],
                }
            ],
        }
    )


def test_generated_schedule_rejects_fabricated_source_ids() -> None:
    payload = _generated_schedule().model_dump()
    payload["tasks"][0]["source_supported"] = True
    payload["tasks"][0]["source_ids"] = ["made-up-source"]

    with pytest.raises(InvalidGeneratedScheduleError, match="not retrieved"):
        validate_generated_schedule(
            payload,
            available_source_ids={"real-source"},
            today=date(2026, 12, 13),
        )


def test_generated_schedule_rejects_quantity_even_when_source_id_is_valid(
    caplog: pytest.LogCaptureFixture,
) -> None:
    payload = _generated_schedule().model_dump()
    payload["tasks"][0]["description"] = "Apply 5 kg of fertilizer to the field."
    payload["tasks"][0]["source_supported"] = True
    payload["tasks"][0]["source_ids"] = ["trusted-source"]

    with pytest.raises(InvalidGeneratedScheduleError, match="unsupported quantity"):
        validate_generated_schedule(
            payload,
            available_source_ids={"trusted-source"},
            today=date(2026, 12, 13),
        )

    assert (
        "task_index=0 field=description "
        "rejection_reason=quantity_with_unit_not_allowed"
    ) in caplog.text
    assert "trusted-source" in caplog.text
    assert "detected_quantity=5 kg" in caplog.text


@pytest.mark.parametrize(
    ("field", "text"),
    [
        ("name", "Apply 5 kg"),
        ("description", "Apply 5 kg of fertilizer to the field."),
        ("frequency", "Every 5 ml"),
    ],
)
def test_generated_schedule_rejects_quantities_in_each_checked_task_field(
    field: str, text: str
) -> None:
    payload = _generated_schedule().model_dump()
    payload["tasks"][0][field] = text

    with pytest.raises(InvalidGeneratedScheduleError, match="unsupported quantity"):
        validate_generated_schedule(
            payload,
            available_source_ids=set(),
            today=date(2026, 12, 13),
        )


def test_generated_schedule_rejects_quantity_in_task_reason() -> None:
    payload = _generated_schedule().model_dump()

    with pytest.raises(InvalidGeneratedScheduleError, match="unsupported quantity"):
        validate_generated_schedule(
            payload,
            available_source_ids=set(),
            today=date(2026, 12, 13),
            task_reasons=["Apply 5 kg of fertilizer."],
        )


def test_generated_schedule_rejects_url_citations_with_safe_diagnostics(
    caplog: pytest.LogCaptureFixture,
) -> None:
    payload = _generated_schedule().model_dump()
    payload["tasks"][0]["description"] = "Follow https://example.com/farming guidance."
    payload["tasks"][0]["source_supported"] = True
    payload["tasks"][0]["source_ids"] = ["trusted-source"]

    with pytest.raises(InvalidGeneratedScheduleError, match="unsupported citation"):
        validate_generated_schedule(
            payload,
            available_source_ids={"trusted-source"},
            today=date(2026, 12, 13),
        )

    assert "task_index=0 field=description rejection_reason=url_citation_not_allowed" in (
        caplog.text
    )
    assert "trusted-source" in caplog.text
    assert "https://example.com" not in caplog.text


def test_generated_schedule_rejects_existing_or_duplicate_tasks() -> None:
    payload = _generated_schedule().model_dump()
    payload["tasks"].append(payload["tasks"][0].copy())

    with pytest.raises(InvalidGeneratedScheduleError, match="duplicate task"):
        validate_generated_schedule(
            payload,
            available_source_ids=set(),
            today=date(2026, 12, 13),
        )

    payload["tasks"].pop()
    with pytest.raises(InvalidGeneratedScheduleError, match="duplicate task"):
        validate_generated_schedule(
            payload,
            available_source_ids=set(),
            today=date(2026, 12, 13),
            existing_task_keys={("inspect the field", date(2026, 12, 15))},
        )


def test_generated_schedule_keeps_date_validation_server_side() -> None:
    payload = _generated_schedule().model_dump()
    payload["tasks"][0]["suggested_date"] = "not-a-date"

    with pytest.raises(InvalidGeneratedScheduleError, match="invalid schedule"):
        validate_generated_schedule(
            payload,
            available_source_ids=set(),
            today=date(2026, 12, 13),
        )

    payload["tasks"][0]["suggested_date"] = "2027-12-14"
    with pytest.raises(InvalidGeneratedScheduleError, match="planning horizon"):
        validate_generated_schedule(
            payload,
            available_source_ids=set(),
            today=date(2026, 12, 13),
        )


def test_replace_schedule_updates_existing_schedule_without_duplicates() -> None:
    user_id = uuid4()
    farm = _farm(user_id)
    crop = _crop(user_id, farm)
    existing = FarmingSchedule(
        id=uuid4(),
        user_id=user_id,
        farm_id=farm.id,
        farmer_crop_id=crop.id,
        generation_model="old-model",
        summary="Old schedule",
        source_documents=[],
        context_summary={},
        generated_at=datetime(2026, 12, 1, tzinfo=UTC),
    )
    old_task = FarmingTask(
        id=uuid4(),
        schedule_id=existing.id,
        user_id=user_id,
        farm_id=farm.id,
        farmer_crop_id=crop.id,
        name="Old task",
        description="An old task that should be replaced.",
        suggested_date=date(2026, 12, 2),
        frequency="once",
        priority="low",
        status="pending",
        source_supported=False,
        source_ids=[],
    )

    class Result:
        def __init__(self, rows) -> None:
            self.rows = rows

        def all(self) -> list[object]:
            return self.rows

    class Session:
        def __init__(self) -> None:
            self.deleted = []
            self.added = []
            self.flushed = 0

        def scalar(self, _statement) -> FarmingSchedule:
            return existing

        def scalars(self, _statement) -> Result:
            return Result([old_task])

        def delete(self, item) -> None:
            self.deleted.append(item)

        def add_all(self, items) -> None:
            now = datetime(2026, 12, 13, tzinfo=UTC)
            for item in items:
                item.id = uuid4()
                item.created_at = now
                item.updated_at = now
            self.added.extend(items)

        def flush(self) -> None:
            self.flushed += 1

    session = Session()
    response = replace_farming_schedule(
        session,
        user_id=user_id,
        farm=farm,
        crop=crop,
        output=_generated_schedule(),
        source_documents=[],
        context_summary={"farm": {"name": farm.name}},
        generation_model="gemini-test",
        generated_at=datetime(2026, 12, 13, tzinfo=UTC),
    )

    assert response.id == existing.id
    assert session.deleted == [old_task]
    assert len(session.added) == 1
    assert session.added[0].name == "Inspect the field"
    assert existing.generation_model == "gemini-test"
    assert session.flushed == 1


def _route_client(monkeypatch, farm: Farm):
    class Session:
        def __init__(self) -> None:
            self.committed = False
            self.rolled_back = False

        def scalar(self, statement):
            entity = statement.column_descriptions[0]["entity"]
            if entity is Farm:
                return farm
            return None

        def commit(self) -> None:
            self.committed = True

        def rollback(self) -> None:
            self.rolled_back = True

    session = Session()
    monkeypatch.setattr(route, "_optional_retrieval", lambda *_args: None)
    monkeypatch.setattr(route, "_optional_weather", lambda *_args: None)
    app = create_app()
    app.dependency_overrides[get_db_session] = lambda: session
    app.dependency_overrides[get_current_user] = lambda: User(
        id=farm.owner_id,
        email="farmer@example.com",
        password_hash="unused",
        display_name="Farmer",
        preferred_language="en",
        is_active=True,
    )
    return TestClient(app), session
