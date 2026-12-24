import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

import app.services.farming_agent as farming_agent
from app.domain.models import Farm
from app.services.farming_agent import FarmingAgentService


def _plan_with_output(monkeypatch, output: object, existing_tasks: object = None):
    farm = Farm(
        id=uuid4(),
        owner_id=uuid4(),
        name="Owned farm",
        latitude=Decimal("18.5"),
        longitude=Decimal("73.8"),
        location="POINT(73.8 18.5)",
    )
    context = {
        "farm": {"name": "Owned farm"},
        "crop": {"name": "Wheat"},
        "weather": {"available": True, "current": {"temperature_celsius": 24}},
        "rag": {
            "available": True,
            "excerpts": [
                {"text": "Source excerpt", "source": {"source_id": "source-1"}}
            ],
        },
    }
    monkeypatch.setattr(
        farming_agent,
        "_planner_context",
        lambda *_args, **_kwargs: (context, [{"source_id": "source-1"}]),
    )

    class Tools:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def _active_crop(self):
            return None

        def get_existing_tasks(self, _arguments):
            if existing_tasks is None:
                return {"tasks": [{"name": "Irrigate", "status": "pending"}]}
            return existing_tasks

    monkeypatch.setattr(farming_agent, "FarmingAgentTools", Tools)

    class Gemini:
        def __init__(self) -> None:
            self.calls = []

        def generate_json(self, **kwargs):
            self.calls.append(kwargs)
            return output

    gemini = Gemini()
    return gemini, FarmingAgentService(gemini).plan(
        session=None,
        user_id=farm.owner_id,
        farm=farm,
        request="Plan this week.",
        retrieval=None,
        weather_service=None,
        language="en",
    )


def _valid_output() -> dict[str, object]:
    return {
        "summary": "A practical plan",
        "tasks": [
            {
                "name": "Inspect field",
                "description": "Check field conditions.",
                "reason": "Routine monitoring.",
                "suggested_date": datetime.now(UTC).date().isoformat(),
                "frequency": "once",
                "priority": "medium",
                "source_supported": True,
                "source_ids": ["source-1"],
            }
        ],
    }


def test_planner_schema_uses_basic_constraints_and_supported_priority_enum() -> None:
    schema = farming_agent.AGENT_RESPONSE_SCHEMA
    properties = schema["properties"]
    task_array = properties["tasks"]
    task_schema = task_array["items"]
    task_properties = task_schema["properties"]
    supported_schema_keywords = {"type", "required", "properties", "items", "enum"}

    def assert_only_supported_schema_keywords(value: object) -> None:
        if isinstance(value, dict):
            if "type" in value:
                assert set(value).issubset(supported_schema_keywords)
            for nested in value.values():
                assert_only_supported_schema_keywords(nested)
        elif isinstance(value, list):
            for nested in value:
                assert_only_supported_schema_keywords(nested)

    assert_only_supported_schema_keywords(schema)
    assert schema["required"] == ["summary", "tasks"]
    assert properties["summary"] == {"type": "string"}
    assert task_array["type"] == "array"
    assert set(task_array) == {"type", "items"}
    assert task_schema["required"] == [
        "name",
        "description",
        "reason",
        "suggested_date",
        "frequency",
        "priority",
    ]
    assert task_properties["name"] == {"type": "string"}
    assert task_properties["description"] == {"type": "string"}
    assert task_properties["reason"] == {"type": "string"}
    assert task_properties["suggested_date"] == {"type": "string"}
    assert task_properties["frequency"] == {"type": "string"}
    assert task_properties["priority"] == {
        "type": "string",
        "enum": ["low", "medium", "high"],
    }
    assert task_properties["source_supported"] == {"type": "boolean"}
    assert task_properties["source_ids"] == {
        "type": "array",
        "items": {"type": "string"},
    }
    assert "source_supported" not in task_schema["required"]
    assert "source_ids" not in task_schema["required"]


def test_planner_supplies_context_and_generates_proposal_in_one_call(monkeypatch) -> None:
    gemini, result = _plan_with_output(monkeypatch, _valid_output())

    assert len(gemini.calls) == 1
    assert gemini.calls[0]["response_schema"] is farming_agent.AGENT_RESPONSE_SCHEMA
    instruction = gemini.calls[0]["system_instruction"]
    assert "Do not include quantities with units" in instruction
    assert "Use source_ids for source references" in instruction
    prompt = gemini.calls[0]["prompt"]
    assert '"temperature_celsius":24' in prompt
    assert '"source_id":"source-1"' in prompt
    assert '"name":"Irrigate"' in prompt
    assert "Retrieved source documents" not in prompt
    assert result.iterations == 1
    assert result.tasks[0].source_ids == ["source-1"]


@pytest.mark.parametrize("priority", ["low", "medium", "high"])
def test_planner_accepts_each_supported_priority(monkeypatch, priority: str) -> None:
    output = _valid_output()
    output["tasks"][0]["priority"] = priority

    _, result = _plan_with_output(monkeypatch, output)

    assert result.tasks[0].priority == priority


def test_planner_defaults_omitted_source_metadata_to_unverified(monkeypatch) -> None:
    output = _valid_output()
    output["tasks"][0].pop("source_supported")
    output["tasks"][0].pop("source_ids")

    _, result = _plan_with_output(monkeypatch, output)

    assert result.tasks[0].source_supported is False
    assert result.tasks[0].source_ids == []


@pytest.mark.parametrize(
    "output",
    [
        {"tasks": _valid_output()["tasks"]},
        {"summary": "A practical plan", "tasks": [{}]},
        {"summary": "A practical plan", "tasks": []},
        {
            "summary": "A practical plan",
            "tasks": [
                {
                    key: value
                    for key, value in _valid_output()["tasks"][0].items()
                    if key != "reason"
                }
            ],
        },
    ],
)
def test_planner_rejects_malformed_or_incomplete_model_output(monkeypatch, output) -> None:
    with pytest.raises(ValueError, match="invalid farming agent proposal"):
        _plan_with_output(monkeypatch, output)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("summary", None),
        ("name", None),
        ("source_supported", None),
        ("source_ids", None),
    ],
)
def test_planner_rejects_explicit_nulls(monkeypatch, field: str, value: object) -> None:
    output = _valid_output()
    if field == "summary":
        output[field] = value
    else:
        output["tasks"][0][field] = value

    with pytest.raises(ValueError, match="invalid farming agent proposal"):
        _plan_with_output(monkeypatch, output)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("priority", "urgent"),
        ("frequency", "x" * 81),
        ("suggested_date", "not-a-date"),
    ],
)
def test_planner_rejects_invalid_task_fields(
    monkeypatch, field: str, value: str
) -> None:
    output = _valid_output()
    output["tasks"][0][field] = value

    with pytest.raises(ValueError, match="invalid farming agent proposal"):
        _plan_with_output(monkeypatch, output)


def test_planner_logs_exact_validation_failure_without_input_values(
    monkeypatch, caplog
) -> None:
    output = _valid_output()
    output["tasks"][0]["priority"] = "urgent"
    caplog.set_level(logging.WARNING, logger="app.services.farming_agent")

    with pytest.raises(ValueError, match="invalid farming agent proposal"):
        _plan_with_output(monkeypatch, output)

    assert "phase=approval" in caplog.text
    assert "tasks.0.priority" in caplog.text
    assert "literal_error" in caplog.text
    assert "'urgent'" not in caplog.text
    assert "Owned farm" not in caplog.text


def test_planner_logs_exact_downstream_schedule_failure(monkeypatch, caplog) -> None:
    output = _valid_output()
    output["tasks"][0]["suggested_date"] = (
        datetime.now(UTC).date() + timedelta(days=366)
    ).isoformat()
    caplog.set_level(logging.WARNING, logger="app.services.farming_agent")

    with pytest.raises(ValueError, match="invalid farming agent proposal"):
        _plan_with_output(monkeypatch, output)

    assert "Farming agent downstream schedule validation failed" in caplog.text
    assert "outside the supported planning horizon" in caplog.text
    assert "Owned farm" not in caplog.text


def test_planner_logs_invalid_existing_task_date_without_date_value(
    monkeypatch, caplog
) -> None:
    caplog.set_level(logging.WARNING, logger="app.services.farming_agent")

    with pytest.raises(ValueError, match="Invalid isoformat string"):
        _plan_with_output(
            monkeypatch,
            _valid_output(),
            existing_tasks={
                "tasks": [
                    {
                        "name": "Irrigate",
                        "status": "pending",
                        "suggested_date": "private-invalid-date",
                    }
                ]
            },
        )

    assert "Farming agent existing task context date invalid" in caplog.text
    assert "private-invalid-date" not in caplog.text


def test_planner_rejects_more_than_twenty_tasks(monkeypatch) -> None:
    output = _valid_output()
    task = output["tasks"][0]
    output["tasks"] = [
        {**task, "name": f"Inspect field {index:02d}"}
        for index in range(21)
    ]

    with pytest.raises(ValueError, match="invalid farming agent proposal"):
        _plan_with_output(monkeypatch, output)


def test_planner_rejects_unsupported_quantity_in_task_reason(monkeypatch) -> None:
    output = _valid_output()
    output["tasks"][0]["reason"] = "Apply 5 kg because the field requires it."

    with pytest.raises(ValueError, match="invalid farming agent proposal"):
        _plan_with_output(monkeypatch, output)
