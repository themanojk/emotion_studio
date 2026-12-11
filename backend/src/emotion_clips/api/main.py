"""FastAPI application: `uvicorn emotion_clips.api.main:app` (make api)."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .. import __version__
from ..core.errors import UserError
from ..core.logging import bind_context, db_stats, reset_context, setup_logging
from ..core.media import MediaStorageError
from ..core.settings import get_settings
from ..dataset.package import PackageError
from ..dataset.review import ReviewError
from ..db.repo import TenantNotFoundError
from ..services.clips import ClipNotFoundError, ForbiddenError, StaleRevisionError
from ..services.library import DuplicateUploadError
from ..services.moments import JobAlreadyRunningError, NothingToBuildError, QueueUnavailableError
from ..services.speakers import SpeakerNotFoundError
from . import library, moments, remote, review, speakers, training
from .routes import router

logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    settings = get_settings()
    setup_logging(0, settings.log_dir, settings.log_json, level=settings.log_level)
    app = FastAPI(title="Emotion Clip Studio API", version=__version__)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def access_log(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        """One line per request: who, what, status, time and database work. Everything logged
        while it runs carries the request id and user. Slow requests are warnings, failures
        errors with their traceback."""
        t0 = time.perf_counter()
        stats = {"queries": 0.0, "ms": 0.0}
        stats_token = db_stats.set(stats)
        ctx = bind_context(req=uuid.uuid4().hex[:6], user=request.headers.get("x-user-handle"))
        path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        try:
            response = await call_next(request)
            ms = (time.perf_counter() - t0) * 1000
            level = (
                logging.ERROR
                if response.status_code >= 500
                else logging.WARNING
                if response.status_code >= 400 or ms >= SLOW_REQUEST_MS
                else logging.INFO
            )
            if request.method == "GET" and level == logging.INFO and "/audio" in path:
                level = logging.DEBUG  # playback is many small range requests
            logger.log(
                level,
                "%s %s -> %s in %.0f ms (db: %d queries, %.0f ms)%s",
                request.method,
                path,
                response.status_code,
                ms,
                stats["queries"],
                stats["ms"],
                " SLOW" if ms >= SLOW_REQUEST_MS else "",
            )
        except Exception:
            logger.exception(
                "%s %s -> 500 after %.0f ms", request.method, path, (time.perf_counter() - t0) * 1000
            )
            raise
        finally:
            reset_context(ctx)
            db_stats.reset(stats_token)
        return response

    # domain errors -> HTTP status, with the message as the detail
    statuses: list[tuple[type[Exception], int]] = [
        (TenantNotFoundError, 404),
        (ClipNotFoundError, 404),
        (SpeakerNotFoundError, 404),
        (ForbiddenError, 403),
        (StaleRevisionError, 409),
        (DuplicateUploadError, 409),
        (ReviewError, 422),
        (JobAlreadyRunningError, 409),
        (NothingToBuildError, 422),
        (QueueUnavailableError, 503),
        (PackageError, 422),
        (MediaStorageError, 503),
        (UserError, 422),  # last: the more specific ones above win
    ]
    for exc_type, code in statuses:
        app.add_exception_handler(exc_type, _handler(code))

    app.include_router(router)
    app.include_router(review.router)
    app.include_router(moments.router)
    app.include_router(library.router)
    app.include_router(speakers.router)
    app.include_router(remote.router)
    app.include_router(training.router)
    return app


SLOW_REQUEST_MS = 2000.0


def _handler(code: int) -> Callable[[Request, Exception], Awaitable[Response]]:
    async def handle(request: Request, exc: Exception) -> Response:
        logger.warning("%s %s refused (%d): %s", request.method, request.url.path, code, exc)
        return JSONResponse(status_code=code, content={"detail": str(exc).strip("'\"")})

    return handle


app = create_app()
