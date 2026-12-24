from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest

import app.services.farming_agent as farming_agent
from app.domain.models import Farm
from app.services.farming_agent import FarmingAgentService


def _plan_with_output(monkeypatch, output: object):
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
            return {"tasks": [{"name": "Irrigate", "status": "pending"}]}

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


def test_planner_schema_matches_approval_model_constraints() -> None:
    schema = farming_agent.AGENT_RESPONSE_SCHEMA
    summary_schema = schema["properties"]["summary"]
    task_schema = schema["properties"]["tasks"]["items"]
    tasks_schema = schema["properties"]["tasks"]
    properties = task_schema["properties"]

    assert schema["required"] == ["summary", "tasks"]
    assert summary_schema == {"type": "string", "minLength": 10, "maxLength": 500}
    assert tasks_schema["minItems"] == 1
    assert tasks_schema["maxItems"] == 20
    assert task_schema["required"] == [
        "name",
        "description",
        "reason",
        "suggested_date",
        "frequency",
        "priority",
    ]
    assert properties["name"] == {"type": "string", "minLength": 3, "maxLength": 120}
    assert properties["description"] == {
        "type": "string",
        "minLength": 10,
        "maxLength": 1_000,
    }
    assert properties["reason"] == {"type": "string", "minLength": 10, "maxLength": 500}
    assert properties["suggested_date"] == {"type": "string", "format": "date"}
    assert properties["frequency"] == {"type": "string", "minLength": 3, "maxLength": 80}
    assert properties["priority"] == {
        "type": "string",
        "enum": ["low", "medium", "high"],
    }
    assert properties["source_supported"] == {"type": "boolean"}
    assert properties["source_ids"] == {
        "type": "array",
        "maxItems": 5,
        "items": {"type": "string"},
    }
    assert "source_supported" not in task_schema["required"]
    assert "source_ids" not in task_schema["required"]
    assert "nullable" not in properties["source_supported"]
    assert "nullable" not in properties["source_ids"]


def test_planner_supplies_context_and_generates_proposal_in_one_call(monkeypatch) -> None:
    gemini, result = _plan_with_output(monkeypatch, _valid_output())

    assert len(gemini.calls) == 1
    assert gemini.calls[0]["response_schema"] is farming_agent.AGENT_RESPONSE_SCHEMA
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


def test_planner_rejects_more_than_twenty_tasks(monkeypatch) -> None:
    output = _valid_output()
    task = output["tasks"][0]
    output["tasks"] = [
        {**task, "name": f"Inspect field {index:02d}"}
        for index in range(21)
    ]

    with pytest.raises(ValueError, match="invalid farming agent proposal"):
        _plan_with_output(monkeypatch, output)
