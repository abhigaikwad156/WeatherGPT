from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import app.services.farming_agent as farming_agent
from app.domain.models import Farm
from app.services.farming_agent import FarmingAgentService


def test_planner_supplies_context_and_generates_proposal_in_one_call(monkeypatch) -> None:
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

    gemini = Gemini()
    result = FarmingAgentService(gemini).plan(
        session=None,
        user_id=farm.owner_id,
        farm=farm,
        request="Plan this week.",
        retrieval=None,
        weather_service=None,
        language="en",
    )

    assert len(gemini.calls) == 1
    assert gemini.calls[0]["response_schema"] is farming_agent.AGENT_RESPONSE_SCHEMA
    prompt = gemini.calls[0]["prompt"]
    assert '"temperature_celsius":24' in prompt
    assert '"source_id":"source-1"' in prompt
    assert '"name":"Irrigate"' in prompt
    assert "Retrieved source documents" not in prompt
    assert result.iterations == 1
    assert result.tasks[0].source_ids == ["source-1"]
