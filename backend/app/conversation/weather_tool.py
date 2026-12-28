"""Verified weather data access used by conversational orchestration."""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
from redis import Redis
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.domain.models import Farm, WeatherAlert, WeatherForecast, WeatherObservation
from app.weather.cache import WeatherCacheBackend
from app.weather.factory import build_cache, build_provider
from app.weather.providers import WeatherProvider, WeatherProviderError
from app.weather.service import WeatherService
from app.weather.types import NormalizedWeather

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class WeatherResult:
    intent: str
    farm_id: UUID
    farm_name: str
    current: dict[str, object] | None = None
    forecast: list[dict[str, object]] | None = None
    rainfall_mm: float | None = None
    alerts: list[dict[str, object]] | None = None
    source: str | None = None
    stale: bool = False
    freshness_at: datetime | None = None

    @property
    def weather_stale(self) -> bool:
        return self.stale

    @property
    def weather_updated_at(self) -> datetime | None:
        return self.freshness_at


class WeatherTool:
    """Read only verified weather records for a farmer-owned farm."""

    def __init__(
        self,
        session: Session,
        user_id: UUID,
        farm_id: UUID | None = None,
        *,
        provider: WeatherProvider | None = None,
        cache: WeatherCacheBackend | None = None,
        http_client: httpx.Client | None = None,
        redis_client: Redis | None = None,
    ) -> None:
        self.session = session
        self.user_id = user_id
        self.farm_id = farm_id
        self.provider = provider
        self.cache = cache
        self.http_client = http_client
        self.redis_client = redis_client

    def _farm(self) -> Farm | None:
        statement = select(Farm).where(Farm.owner_id == self.user_id)
        if self.farm_id is not None:
            statement = statement.where(Farm.id == self.farm_id)
        return self.session.scalar(statement.order_by(Farm.created_at.asc()))

    def run(self, intent: str) -> WeatherResult | None:
        farm = self._farm()
        if farm is None:
            return None
        fallback_weather = None
        if intent in {"CURRENT_WEATHER", "FORECAST", "RAINFALL"}:
            try:
                fallback_weather = self._ensure_weather_data(farm, intent)
            except WeatherProviderError as error:
                logger.warning(
                    "Weather provider unavailable; returning stored readings only (%s)",
                    type(error).__name__,
                )
        if intent == "CURRENT_WEATHER":
            return self.current_weather(farm, fallback_weather)
        if intent == "FORECAST":
            return self.forecast(farm, fallback_weather)
        if intent == "RAINFALL":
            return self.rainfall(farm, fallback_weather)
        if intent == "WEATHER_ALERT":
            return self.alerts(farm)
        return WeatherResult(intent, farm.id, farm.name)

    def _ensure_weather_data(self, farm: Farm, intent: str) -> NormalizedWeather | None:
        """Refresh absent or expired readings through the configured cache boundary."""
        now = datetime.now(UTC)
        freshness_limit = timedelta(seconds=get_settings().weather_cache_ttl_seconds)
        needs_refresh = True
        if intent in {"CURRENT_WEATHER", "RAINFALL"}:
            observation = self.session.scalar(
                select(WeatherObservation)
                .where(WeatherObservation.farm_id == farm.id)
                .order_by(WeatherObservation.observed_at.desc())
            )
            if observation and _is_fresh(observation.observed_at, now, freshness_limit):
                return None
            needs_refresh = observation is not None
        else:
            latest_forecast_issued_at = self.session.scalar(
                select(func.max(WeatherForecast.issued_at)).where(
                    WeatherForecast.farm_id == farm.id,
                    WeatherForecast.forecast_for >= now,
                    WeatherForecast.forecast_for <= now + timedelta(days=3),
                )
            )
            if latest_forecast_issued_at and _is_fresh(
                latest_forecast_issued_at, now, freshness_limit
            ):
                return None
            needs_refresh = latest_forecast_issued_at is not None
        settings = get_settings()
        provider = self.provider
        if provider is None:
            provider = (
                build_provider(settings, self.http_client)
                if self.http_client is not None
                else build_provider(settings)
            )
        cache = self.cache
        if cache is None:
            cache = (
                build_cache(settings, redis_client=self.redis_client)
                if self.redis_client is not None
                else build_cache(settings)
            )
        return WeatherService(
            self.session,
            provider,
            cache,
        ).get_weather(farm, refresh=needs_refresh)

    def current_weather(
        self, farm: Farm, fallback_weather: NormalizedWeather | None = None
    ) -> WeatherResult:
        observation = self.session.scalar(
            select(WeatherObservation)
            .where(WeatherObservation.farm_id == farm.id)
            .order_by(WeatherObservation.observed_at.desc())
        )
        current = None
        source = None
        normalized_current = fallback_weather.current if fallback_weather else None
        if (
            fallback_weather is not None
            and normalized_current is not None
            and (observation is None or normalized_current.observed_at > observation.observed_at)
        ):
            observed_at = normalized_current.observed_at
            current = {
                "observed_at": observed_at,
                "temperature_celsius": normalized_current.temperature_celsius,
                "humidity_percent": normalized_current.humidity_percent,
                "rainfall_mm": normalized_current.rainfall_mm,
                "wind_speed_kph": normalized_current.wind_speed_kph,
            }
            source = fallback_weather.provider
        elif observation is not None:
            observed_at = observation.observed_at
            current = {
                "observed_at": observation.observed_at,
                "temperature_celsius": observation.temperature_celsius,
                "humidity_percent": observation.humidity_percent,
                "rainfall_mm": observation.rainfall_mm,
                "wind_speed_kph": observation.wind_speed_kph,
            }
            source = observation.provider
        else:
            observed_at = None
        return WeatherResult(
            "CURRENT_WEATHER",
            farm.id,
            farm.name,
            current=current,
            source=source,
            stale=observed_at is not None
            and not _is_fresh(
                observed_at,
                datetime.now(UTC),
                timedelta(seconds=get_settings().weather_cache_ttl_seconds),
            ),
            freshness_at=observed_at,
        )

    def forecast(
        self, farm: Farm, fallback_weather: NormalizedWeather | None = None
    ) -> WeatherResult:
        now = datetime.now(UTC)
        forecasts = self.session.scalars(
            select(WeatherForecast)
            .where(
                WeatherForecast.farm_id == farm.id,
                WeatherForecast.forecast_for >= now,
                WeatherForecast.forecast_for <= now + timedelta(days=3),
            )
            .order_by(WeatherForecast.forecast_for.asc())
        ).all()
        latest_by_date = {}
        for item in forecasts:
            key = item.forecast_for.date()
            current = latest_by_date.get(key)
            if current is None or item.issued_at > current.issued_at:
                latest_by_date[key] = item
        forecasts = sorted(latest_by_date.values(), key=lambda item: item.forecast_for)
        issued_at = max((item.issued_at for item in forecasts), default=None)
        use_cached_forecast = fallback_weather is not None and (
            issued_at is None or fallback_weather.fetched_at > issued_at
        )
        if use_cached_forecast and fallback_weather is not None:
            issued_at = fallback_weather.fetched_at
            return WeatherResult(
                "FORECAST",
                farm.id,
                farm.name,
                forecast=[
                    {
                        "forecast_for": item.forecast_for,
                        "temperature_min_celsius": item.temperature_min_celsius,
                        "temperature_max_celsius": item.temperature_max_celsius,
                        "precipitation_mm": item.precipitation_mm,
                        "rain_probability_percent": item.rain_probability_percent,
                    }
                    for item in fallback_weather.daily
                ],
                source=fallback_weather.provider,
                stale=not _is_fresh(
                    issued_at,
                    now,
                    timedelta(seconds=get_settings().weather_cache_ttl_seconds),
                ),
                freshness_at=issued_at,
            )
        return WeatherResult(
            "FORECAST",
            farm.id,
            farm.name,
            forecast=[
                {
                    "forecast_for": item.forecast_for,
                    "temperature_min_celsius": item.temperature_min_celsius,
                    "temperature_max_celsius": item.temperature_max_celsius,
                    "precipitation_mm": item.precipitation_mm,
                    "rain_probability_percent": item.rain_probability_percent,
                }
                for item in forecasts
            ],
            source=forecasts[0].provider if forecasts else None,
            stale=issued_at is not None
            and not _is_fresh(
                issued_at,
                now,
                timedelta(seconds=get_settings().weather_cache_ttl_seconds),
            ),
            freshness_at=issued_at,
        )

    def rainfall(
        self, farm: Farm, fallback_weather: NormalizedWeather | None = None
    ) -> WeatherResult:
        observation = self.session.scalar(
            select(WeatherObservation)
            .where(WeatherObservation.farm_id == farm.id)
            .order_by(WeatherObservation.observed_at.desc())
        )
        rainfall = (
            float(observation.rainfall_mm) if observation and observation.rainfall_mm else None
        )
        observed_at = observation.observed_at if observation else None
        normalized_current = fallback_weather.current if fallback_weather else None
        use_cached_current = normalized_current is not None and (
            observation is None or normalized_current.observed_at > observation.observed_at
        )
        if use_cached_current and normalized_current is not None:
            rainfall = normalized_current.rainfall_mm
            observed_at = normalized_current.observed_at
        return WeatherResult(
            "RAINFALL",
            farm.id,
            farm.name,
            rainfall_mm=rainfall,
            source=(
                observation.provider
                if observation
                else fallback_weather.provider
                if fallback_weather is not None
                else None
            ),
            stale=observed_at is not None
            and not _is_fresh(
                observed_at,
                datetime.now(UTC),
                timedelta(seconds=get_settings().weather_cache_ttl_seconds),
            ),
            freshness_at=observed_at,
        )

    def alerts(self, farm: Farm) -> WeatherResult:
        now = datetime.now(UTC)
        alerts = self.session.scalars(
            select(WeatherAlert)
            .where(
                WeatherAlert.user_id == self.user_id,
                WeatherAlert.farm_id == farm.id,
                WeatherAlert.starts_at <= now,
                (WeatherAlert.ends_at.is_(None) | (WeatherAlert.ends_at >= now)),
            )
            .order_by(WeatherAlert.starts_at.desc())
        ).all()
        return WeatherResult(
            "WEATHER_ALERT",
            farm.id,
            farm.name,
            alerts=[
                {
                    "id": item.id,
                    "severity": item.severity.value,
                    "title": item.title,
                    "body": item.body,
                    "starts_at": item.starts_at,
                    "ends_at": item.ends_at,
                }
                for item in alerts
            ],
        )


def _is_fresh(timestamp: datetime, now: datetime, max_age: timedelta) -> bool:
    normalized = timestamp.replace(tzinfo=UTC) if timestamp.tzinfo is None else timestamp
    return now - max_age <= normalized.astimezone(UTC) <= now
