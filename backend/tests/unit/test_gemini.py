import json

import httpx
import pytest

from app.conversation.gemini import GeminiChatService, GeminiConfigurationError, GeminiResponseError
from app.core.config import Settings


def test_gemini_response_uses_key_and_returns_generated_text() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-goog-api-key"] == "test-key"
        assert request.url.path.endswith("/models/gemini-3.6-flash:generateContent")
        prompt = json.loads(request.content)
        assert (
            "use only information explicitly present"
            in (prompt["system_instruction"]["parts"][0]["text"])
        )
        assert (
            "Never add plausible but unstated practices"
            in (prompt["system_instruction"]["parts"][0]["text"])
        )
        assert (
            "do not state crop-specific stage durations"
            in (prompt["system_instruction"]["parts"][0]["text"])
        )
        generation_config = json.loads(request.content)["generationConfig"]
        assert generation_config["maxOutputTokens"] == 2048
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


def test_gemini_retries_an_incomplete_response_with_a_larger_token_budget() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        max_output_tokens = json.loads(request.content)["generationConfig"]["maxOutputTokens"]
        if calls == 1:
            assert max_output_tokens == 2048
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
        assert max_output_tokens == 4096
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {"parts": [{"text": "Complete answer."}]},
                        "finishReason": "STOP",
                    }
                ]
            },
        )

    service = GeminiChatService(
        Settings(jwt_secret_key="x" * 32, gemini_api_key="test-key"),
        httpx.Client(transport=httpx.MockTransport(handler)),
    )

    assert service.respond("Explain irrigation", "en", "No live weather data.") == (
        "Complete answer."
    )
    assert calls == 2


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
        response_schema={"type": "object"},
        tool_executor=execute,
    )

    assert result["summary"] == "A grounded plan"
    assert executed == ["get_farm_details", "get_weather"]
    assert len(events) == 4
    assert iterations == 2
