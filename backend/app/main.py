"""FastAPI application entry point for PAIOS."""

import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from app.api.health import router as health_router
from app.api.v1 import v1_router
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging, correlation_id_ctx
from app.db.session import create_db_engine, create_session_factory
from app.providers.factory import build_model_provider

logger = logging.getLogger("paios.api")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Initialize and tear down application-level resources."""
    settings: Settings = app.state.settings
    logger.info(
        "PAIOS backend starting",
        extra={"environment": settings.app_env, "version": settings.app_version},
    )
    yield
    provider = getattr(app.state, "model_provider", None)
    if provider is not None and hasattr(provider, "close"):
        provider.close()
    engine = getattr(app.state, "db_engine", None)
    if engine is not None:
        engine.dispose()
    logger.info("PAIOS backend stopping")


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    resolved_settings = settings or get_settings()
    configure_logging(resolved_settings.log_level)

    app = FastAPI(
        title=resolved_settings.app_name,
        version=resolved_settings.app_version,
        docs_url="/docs" if resolved_settings.app_env == "development" else None,
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    app.state.model_provider = build_model_provider(resolved_settings)
    app.state.provider_test_status = None
    if resolved_settings.database_url is not None:
        engine = create_db_engine(resolved_settings.database_url.get_secret_value())
        app.state.db_engine = engine
        app.state.session_factory = create_session_factory(engine)
    else:
        app.state.db_engine = None
        app.state.session_factory = None

    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Correlation-ID", "X-CSRF-Token"],
    )

    @app.middleware("http")
    async def correlation_and_access_log_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        correlation_id = request.headers.get("X-Correlation-ID") or str(uuid.uuid4())
        token = correlation_id_ctx.set(correlation_id)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            correlation_id_ctx.reset(token)
        response.headers["X-Correlation-ID"] = correlation_id
        logger.info(
            "HTTP request completed",
            extra={
                "method": request.method,
                "path": request.url.path,
                "status_code": response.status_code,
                "duration_ms": duration_ms,
                "correlation_id": correlation_id,
            },
        )
        return response

    app.include_router(health_router)
    app.include_router(v1_router)
    return app


app = create_app()
