import json
import logging

import httpx
import pytest

from app.conversation.gemini import GeminiChatService, GeminiConfigurationError, GeminiResponseError
from app.core.config import Settings
from app.services.farming_agent import AGENT_RESPONSE_SCHEMA


def test_gemini_response_uses_key_and_returns_generated_text() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-goog-api-key"] == "test-key"
        assert request.url.path.endswith("/models/gemini-3.6-flash:generateContent")
        prompt = json.loads(request.content)
        instruction = prompt["system_instruction"]["parts"][0]["text"]
        assert "Use supplied excerpts for source-grounded claims" in instruction
        assert "You are WeatherGPT, a practical agricultural assistant." in instruction
        assert "Never invent local conditions" in instruction
        assert "Do not state crop-specific stage durations" in instruction
        generation_config = json.loads(request.content)["generationConfig"]
        assert generation_config["maxOutputTokens"] == 4096
        assert generation_config["thinkingConfig"] == {"thinkingLevel": "low"}
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": "Use drip irrigation tomorrow."}]}}]
            },
        )

    service = GeminiChatService(
        Settings(
            jwt_secret_key="x" * 32,
            gemini_api_key="test-key",
            gemini_model="gemini-3.6-flash",
        ),
        httpx.Client(transport=httpx.MockTransport(handler)),
    )

    assert service.respond("Should I irrigate?", "en", "No live weather is available.") == (
        "Use drip irrigation tomorrow."
    )


def test_gemini_response_requires_a_key() -> None:
    service = GeminiChatService(Settings(jwt_secret_key="x" * 32, gemini_api_key=None))

    with pytest.raises(GeminiConfigurationError, match="GEMINI_API_KEY"):
        service.respond("Hello", "en", "No context")


def test_gemini_stream_response_yields_text_and_logs_usage(caplog) -> None:
    caplog.set_level(logging.INFO, logger="app.conversation.gemini")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/models/gemini-3.6-flash:streamGenerateContent")
        assert request.url.params["alt"] == "sse"
        events = (
            {"candidates": [{"content": {"parts": [{"text": "Grounded "}]}}]},
            {
                "candidates": [{"content": {"parts": [{"text": "answer."}]}}],
                "usageMetadata": {
                    "promptTokenCount": 32,
                    "candidatesTokenCount": 4,
                    "totalTokenCount": 36,
                },
            },
        )
        body = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=body,
        )

    service = GeminiChatService(
        Settings(
            jwt_secret_key="x" * 32,
            gemini_api_key="test-key",
            gemini_model="gemini-3.6-flash",
        ),
        httpx.Client(transport=httpx.MockTransport(handler)),
    )

    assert list(service.respond_stream("Question", "en", "Verified context")) == [
        "Grounded ",
        "answer.",
    ]
    assert "prompt_tokens=32 output_tokens=4 total_tokens=36" in caplog.text


def test_gemini_stream_does_not_retry_after_partial_output(monkeypatch) -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        events = [
            {"candidates": [{"content": {"parts": [{"text": "Partial"}]}}]},
            {
                "candidates": [
                    {
                        "content": {"parts": [{"text": " incomplete"}]},
                        "finishReason": "MAX_TOKENS",
                    }
                ]
            },
        ]
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content="".join(f"data: {json.dumps(event)}\n\n" for event in events),
        )

    monkeypatch.setattr("app.conversation.gemini.time.sleep", lambda _delay: None)
    service = GeminiChatService(
        Settings(jwt_secret_key="x" * 32, gemini_api_key="test-key", gemini_max_retries=3),
        httpx.Client(transport=httpx.MockTransport(handler)),
    )
    response = service.respond_stream("Question", "en", "Verified context")

    assert next(response) == "Partial"
    assert next(response) == " incomplete"
    with pytest.raises(GeminiResponseError, match="response limit"):
        next(response)
    assert calls == 1


def test_gemini_response_surfaces_provider_errors() -> None:
    service = GeminiChatService(
        Settings(jwt_secret_key="x" * 32, gemini_api_key="test-key"),
        httpx.Client(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    404, json={"error": {"message": "models/gemini-unknown was not found"}}
                )
            )
        ),
    )

    with pytest.raises(GeminiResponseError, match="gemini-unknown"):
        service.respond("Hello", "en", "No context")


def test_gemini_does_not_repeat_generation_after_max_tokens() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        max_output_tokens = json.loads(request.content)["generationConfig"]["maxOutputTokens"]
        assert max_output_tokens == 4096
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {"parts": [{"text": "Incomplete answer"}]},
                        "finishReason": "MAX_TOKENS",
                    }
                ]
            },
        )

    service = GeminiChatService(
        Settings(jwt_secret_key="x" * 32, gemini_api_key="test-key"),
        httpx.Client(transport=httpx.MockTransport(handler)),
    )

    with pytest.raises(GeminiResponseError, match="response limit"):
        service.respond("Explain irrigation", "en", "No live weather data.")
    assert calls == 1


def test_gemini_rate_limit_fails_without_retry_and_surfaces_retry_after() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            429,
            headers={"Retry-After": "7"},
            json={"error": {"message": "quota exceeded"}},
        )

    service = GeminiChatService(
        Settings(jwt_secret_key="x" * 32, gemini_api_key="test-key"),
        httpx.Client(transport=httpx.MockTransport(handler)),
    )

    with pytest.raises(GeminiResponseError, match="Retry-After: 7"):
        service.respond("Hello", "en", "No context")
    assert calls == 1


def test_gemini_retries_transient_service_unavailable(monkeypatch) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls < 3:
            return httpx.Response(503, json={"error": {"message": "temporarily unavailable"}})
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": "Ready."}]}}]},
        )

    monkeypatch.setattr("app.conversation.gemini.time.sleep", lambda _delay: None)
    service = GeminiChatService(
        Settings(
            jwt_secret_key="x" * 32,
            gemini_api_key="test-key",
            gemini_max_retries=2,
            gemini_retry_backoff_seconds=0,
        ),
        httpx.Client(transport=httpx.MockTransport(handler)),
    )

    assert service.respond("Hello", "en", "No context") == "Ready."
    assert calls == 3


def test_gemini_exhausted_transient_retries_preserve_provider_error(monkeypatch) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(503, json={"error": {"message": "capacity exhausted"}})

    monkeypatch.setattr("app.conversation.gemini.time.sleep", lambda _delay: None)
    service = GeminiChatService(
        Settings(
            jwt_secret_key="x" * 32,
            gemini_api_key="test-key",
            gemini_max_retries=2,
            gemini_retry_backoff_seconds=0,
        ),
        httpx.Client(transport=httpx.MockTransport(handler)),
    )

    with pytest.raises(
        GeminiResponseError,
        match=r"Gemini request failed \(503\): capacity exhausted",
    ):
        service.respond("Hello", "en", "No context")
    assert calls == 3


def test_gemini_tool_agent_executes_multiple_tools_and_returns_final_json() -> None:
    calls = 0
    executed: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {"functionCall": {"name": "get_farm_details", "args": {}}},
                                    {"functionCall": {"name": "get_weather", "args": {}}},
                                ]
                            }
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"text": '{"summary":"A grounded plan","tasks":[]}'}]}}
                ]
            },
        )

    def execute(name: str, _arguments: dict[str, object]) -> dict[str, object]:
        executed.append(name)
        return {"tool": name, "available": True}

    service = GeminiChatService(
        Settings(jwt_secret_key="x" * 32, gemini_api_key="test-key"),
        httpx.Client(transport=httpx.MockTransport(handler)),
    )

    result, events, iterations = service.run_tool_agent(
        system_instruction="Use tools.",
        prompt="Plan.",
        tools=[{"function_declarations": []}],
        tool_executor=execute,
    )

    assert result["summary"] == "A grounded plan"
    assert executed == ["get_farm_details", "get_weather"]
    assert len(events) == 4
    assert iterations == 2


def test_gemini_generate_json_uses_response_schema() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["generationConfig"]["responseMimeType"] == "application/json"
        assert payload["generationConfig"]["responseSchema"] == AGENT_RESPONSE_SCHEMA
        assert "tools" not in payload
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": '{"summary":"Plan"}'}]}}]},
        )

    service = GeminiChatService(
        Settings(jwt_secret_key="x" * 32, gemini_api_key="test-key"),
        httpx.Client(transport=httpx.MockTransport(handler)),
    )

    assert service.generate_json(
        system_instruction="Return a plan.",
        prompt="Plan this farm.",
        response_schema=AGENT_RESPONSE_SCHEMA,
    ) == {"summary": "Plan"}


def test_gemini_generate_json_logs_response_metadata_without_response_text(caplog) -> None:
    private_text = "private-farm-name"
    caplog.set_level(logging.INFO, logger="app.conversation.gemini")

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "responseId": "response-123",
                "modelVersion": "gemini-test-version",
                "promptFeedback": {
                    "blockReason": "OTHER",
                    "safetyRatings": [
                        {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "probability": "LOW"}
                    ],
                },
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "safetyRatings": [
                            {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "probability": "LOW"}
                        ],
                        "content": {"parts": [{"text": f"{private_text} {{ malformed"}]},
                    }
                ],
            },
        )

    service = GeminiChatService(
        Settings(jwt_secret_key="x" * 32, gemini_api_key="test-key"),
        httpx.Client(transport=httpx.MockTransport(handler)),
    )

    with pytest.raises(GeminiResponseError, match="invalid JSON"):
        service.generate_json(
            system_instruction="Return JSON.",
            prompt="Private prompt content.",
            response_schema=AGENT_RESPONSE_SCHEMA,
        )

    assert "http_status=200" in caplog.text
    assert "response_id=response-123" in caplog.text
    assert "candidate_count=1" in caplog.text
    assert "finish_reasons=['STOP']" in caplog.text
    assert "prompt_block_reason=OTHER" in caplog.text
    assert "HARM_CATEGORY_DANGEROUS_CONTENT" in caplog.text
    assert "Gemini JSON parsing failed" in caplog.text
    assert private_text not in caplog.text
    assert "Private prompt content." not in caplog.text
    assert "test-key" not in caplog.text


def test_gemini_generate_json_logs_empty_response_and_prompt_block(caplog) -> None:
    caplog.set_level(logging.INFO, logger="app.conversation.gemini")
    service = GeminiChatService(
        Settings(jwt_secret_key="x" * 32, gemini_api_key="test-key"),
        httpx.Client(
            transport=httpx.MockTransport(
                lambda _request: httpx.Response(
                    200,
                    json={
                        "promptFeedback": {
                            "blockReason": "SAFETY",
                            "safetyRatings": [
                                {
                                    "category": "HARM_CATEGORY_DANGEROUS_CONTENT",
                                    "probability": "HIGH",
                                }
                            ],
                        },
                        "candidates": [],
                    },
                )
            )
        ),
    )

    with pytest.raises(GeminiResponseError, match="no JSON response"):
        service.generate_json(
            system_instruction="Return JSON.",
            prompt="Plan.",
            response_schema=AGENT_RESPONSE_SCHEMA,
        )

    assert "candidate_count=0" in caplog.text
    assert "prompt_block_reason=SAFETY" in caplog.text
    assert "Gemini JSON response text empty=true" in caplog.text


def test_gemini_http_error_logs_safe_status_metadata_only(caplog) -> None:
    private_error = "private-farm-error-detail"

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            headers={"x-goog-request-id": "request-123"},
            json={
                "error": {
                    "code": 400,
                    "status": "INVALID_ARGUMENT",
                    "message": private_error,
                }
            },
        )

    service = GeminiChatService(
        Settings(jwt_secret_key="x" * 32, gemini_api_key="test-key"),
        httpx.Client(transport=httpx.MockTransport(handler)),
    )

    with pytest.raises(GeminiResponseError):
        service.generate_json(
            system_instruction="Return JSON.",
            prompt="Private prompt content.",
            response_schema=AGENT_RESPONSE_SCHEMA,
        )

    assert "http_status=400" in caplog.text
    assert "request_id=request-123" in caplog.text
    assert "provider_error_code=400" in caplog.text
    assert "provider_error_status=INVALID_ARGUMENT" in caplog.text
    assert private_error not in caplog.text
    assert "Private prompt content." not in caplog.text
    assert "test-key" not in caplog.text


def test_planner_gemini_does_not_retry_quota_responses(monkeypatch) -> None:
    calls = 0
    delays: list[float] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, json={"error": {"message": "quota exceeded"}})

    monkeypatch.setattr("app.conversation.gemini.time.sleep", delays.append)
    service = GeminiChatService(
        Settings(
            jwt_secret_key="x" * 32,
            gemini_api_key="test-key",
            gemini_max_retries=3,
        ),
        httpx.Client(transport=httpx.MockTransport(handler)),
        retry_quota_errors=False,
    )

    with pytest.raises(GeminiResponseError, match="quota exceeded"):
        service.generate_json(
            system_instruction="Return JSON.",
            prompt="Plan.",
            response_schema={"type": "object"},
        )
    assert calls == 1
    assert delays == []
