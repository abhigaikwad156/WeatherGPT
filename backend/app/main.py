from contextlib import asynccontextmanager

import httpx
import jwt
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.rate_limit import RequestRateLimiter
from app.api.v1.router import api_router
from app.api.v1.routes.crop_health import router as crop_health_router
from app.core.config import get_settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging
from app.core.security import decode_access_token


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging(get_settings().log_level)
    app.state.gemini_http_client = httpx.Client(timeout=60)
    app.state.embedding_http_client = httpx.Client(timeout=20)
    try:
        yield
    finally:
        app.state.gemini_http_client.close()
        app.state.embedding_http_client.close()
        app.state.request_limiter.close()


_REQUEST_LIMITS = {
    "/auth/login": ("authentication", 20, 0, 60),
    "/auth/register": ("authentication", 20, 0, 60),
    "/conversations/messages": ("chat", 60, 20, 60),
    "/crop-health/analyze": ("crop-health", 30, 10, 60),
    "/farming-tasks/agent": ("planner", 30, 10, 60),
}


def _request_limit_checks(request: Request) -> tuple[str, list[tuple[str, str, int, int]]] | None:
    if request.method != "POST":
        return None
    matching = next(
        (
            limits
            for suffix, limits in _REQUEST_LIMITS.items()
            if request.url.path.endswith(suffix)
        ),
        None,
    )
    if matching is None:
        return None

    scope, ip_limit, user_limit, window_seconds = matching
    client_ip = request.client.host if request.client else "unknown"
    checks = [(f"{scope}:ip", client_ip, ip_limit, window_seconds)]
    if user_limit:
        authorization = request.headers.get("authorization", "")
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() == "bearer" and token:
            try:
                user_id = str(decode_access_token(token))
            except (ValueError, jwt.InvalidTokenError):
                user_id = ""
            if user_id:
                checks.append((f"{scope}:user", user_id, user_limit, window_seconds))
    return scope, checks


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        debug=settings.debug,
        lifespan=lifespan,
        openapi_url=f"{settings.api_v1_prefix}/openapi.json",
        docs_url="/docs",
        redoc_url="/redoc",
    )
    app.state.request_limiter = RequestRateLimiter(settings.redis_url)

    @app.middleware("http")
    async def enforce_request_limits(request: Request, call_next):
        limited_request = _request_limit_checks(request)
        if limited_request is not None:
            scope, checks = limited_request
            retry_after = await run_in_threadpool(
                app.state.request_limiter.first_blocked, checks
            )
            if retry_after is not None:
                return JSONResponse(
                    status_code=429,
                    content={
                        "detail": (
                            f"Too many {scope} requests. Please retry in "
                            f"{retry_after} seconds."
                        )
                    },
                    headers={"Retry-After": str(retry_after)},
                )
        return await call_next(request)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Accept", "Authorization", "Content-Type", "X-Request-ID"],
    )
    app.include_router(api_router, prefix=settings.api_v1_prefix)
    app.include_router(crop_health_router, prefix="/api", include_in_schema=False)
    register_exception_handlers(app)
    return app


app = create_app()
