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


def test_planner_schema_keeps_only_essential_generation_constraints() -> None:
    schema = farming_agent.AGENT_RESPONSE_SCHEMA
    task_schema = schema["properties"]["tasks"]["items"]

    def assert_no_complex_constraints(value: object) -> None:
        if isinstance(value, dict):
            assert not {"minItems", "maxItems", "format", "enum"}.intersection(value)
            for nested in value.values():
                assert_no_complex_constraints(nested)
        elif isinstance(value, list):
            for nested in value:
                assert_no_complex_constraints(nested)

    assert_no_complex_constraints(schema)
    assert schema["required"] == ["summary", "tasks"]
    assert task_schema["required"] == [
        "name",
        "description",
        "reason",
        "suggested_date",
        "frequency",
        "priority",
    ]
    assert {"source_supported", "source_ids"}.issubset(task_schema["properties"])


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
    ],
)
def test_planner_rejects_malformed_or_incomplete_model_output(monkeypatch, output) -> None:
    with pytest.raises(ValueError, match="invalid farming agent proposal"):
        _plan_with_output(monkeypatch, output)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("priority", "urgent"),
        ("frequency", "x" * 81),
    ],
)
def test_planner_keeps_task_field_validation_server_side(
    monkeypatch, field: str, value: str
) -> None:
    output = _valid_output()
    output["tasks"][0][field] = value

    with pytest.raises(ValueError, match="invalid farming agent proposal"):
        _plan_with_output(monkeypatch, output)
