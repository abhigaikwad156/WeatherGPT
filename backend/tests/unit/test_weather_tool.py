from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from app.conversation.explanation import WeatherExplanationService
from app.conversation.weather_tool import WeatherTool
from app.weather.providers import WeatherProviderError


def _weather_tool(monkeypatch, observed_at):
    import app.conversation.weather_tool as weather_tool_module

    observation = SimpleNamespace(
        observed_at=observed_at,
        temperature_celsius=18,
        humidity_percent=50,
        rainfall_mm=0,
        wind_speed_kph=5,
        provider="test-provider",
    )

    class Session:
        def scalar(self, _statement):
            return observation

    class Farm:
        id = uuid4()
        name = "Test farm"

    tool = WeatherTool(Session(), uuid4(), Farm.id)
    monkeypatch.setattr(tool, "_farm", lambda: Farm())
    monkeypatch.setattr(
        weather_tool_module,
        "get_settings",
        lambda: SimpleNamespace(weather_cache_ttl_seconds=300),
    )

    class FailedRefresh:
        def __init__(self, *_args):
            pass

        def get_weather(self, _farm, *, refresh=False):
            assert refresh is True
            raise WeatherProviderError("provider unavailable")

    monkeypatch.setattr(weather_tool_module, "WeatherService", FailedRefresh)
    monkeypatch.setattr(weather_tool_module, "build_provider", lambda _settings: object())
    monkeypatch.setattr(weather_tool_module, "build_cache", lambda _settings: None)
    return tool


def test_expired_observation_is_refreshed_and_labeled_stale_on_failure(monkeypatch) -> None:
    observed_at = datetime.now(UTC) - timedelta(hours=1)
    result = _weather_tool(monkeypatch, observed_at).run("CURRENT_WEATHER")

    assert result is not None
    assert result.stale is True
    assert result.freshness_at == observed_at
    explanation = WeatherExplanationService().explain(result, "en")
    assert "stale" in explanation
    assert observed_at.isoformat() in explanation
    assert "must not be treated as current" in explanation


def test_recent_observation_does_not_force_a_weather_refresh(monkeypatch) -> None:
    observed_at = datetime.now(UTC) - timedelta(seconds=60)
    result = _weather_tool(monkeypatch, observed_at).run("CURRENT_WEATHER")

    assert result is not None
    assert result.stale is False
