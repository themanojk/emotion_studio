"""FastAPI application: `uvicorn emotion_clips.api.main:app` (make api)."""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .. import __version__
from ..core.errors import UserError
from ..core.logging import setup_logging
from ..core.media import MediaStorageError
from ..core.settings import get_settings
from ..dataset.package import PackageError
from ..dataset.review import ReviewError
from ..db.repo import TenantNotFoundError
from ..services.clips import ClipNotFoundError, ForbiddenError, StaleRevisionError
from ..services.library import DuplicateUploadError
from ..services.moments import JobAlreadyRunningError, NothingToBuildError, QueueUnavailableError
from ..services.speakers import SpeakerNotFoundError
from . import library, moments, remote, review, speakers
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
        t0 = time.perf_counter()
        response = await call_next(request)
        logger.info(
            "%s %s -> %s (%.0f ms)",
            request.method,
            request.url.path,
            response.status_code,
            (time.perf_counter() - t0) * 1000,
        )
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
    return app


def _handler(code: int) -> Callable[[Request, Exception], Awaitable[Response]]:
    async def handle(_: Request, exc: Exception) -> Response:
        logger.info("-> %d: %s", code, exc)
        return JSONResponse(status_code=code, content={"detail": str(exc).strip("'\"")})

    return handle


app = create_app()
