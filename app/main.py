"""Builds the app: settings -> database -> intake / scheduler -> routes.

Start:  python -m app          (uses host/port from config.yaml, default 127.0.0.1:9010)
Or:     uvicorn app.main:app --host 127.0.0.1 --port 9010
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .api import monitor, v1
from .api.deps import ApiError
from .config import APP_VERSION, Settings, load_settings
from .db import Database
from .ingest import Ingestor
from .parsers import get_parser
from .scheduler import Scheduler

log = logging.getLogger("datacenter")

DESCRIPTION = """
Central data center for LoRa sensors. Downstream users have three endpoints:
`GET /api/v1/latest`, `GET /api/v1/day` and `GET /api/v1/daysum`.

* **Full downstream guide:** [/guide](/guide)
* **API key:** send yours in the `X-API-Key` header.
* **Time:** German local time with its offset, ISO 8601, like `2026-11-28T15:45:00+01:00`.
"""


def create_app(settings: Settings | None = None, start_background: bool = True) -> FastAPI:
    settings = settings or load_settings()
    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for s in settings.sources:
        get_parser(s.parser)  # unknown parser in config -> fail at start-up, not later while running

    db = Database(settings.db_path)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        version = db.migrate()
        log.info("Database %s (schema v%d)", settings.db_path, version)
        ingestor = Ingestor(settings, db)
        ingestor.apply_device_config()
        await ingestor.start()
        app.state.ingestor = ingestor
        scheduler = Scheduler(settings, db, ingestor)
        app.state.scheduler = scheduler
        if start_background:
            scheduler.start()
        try:
            yield
        finally:
            await scheduler.stop()
            await ingestor.close()

    app = FastAPI(title="Data Center API", version=APP_VERSION, description=DESCRIPTION, lifespan=lifespan,
                  openapi_tags=[{"name": "Data"}, {"name": "Intake"}])
    app.state.settings = settings
    app.state.db = db
    app.state.scheduler = None

    if settings.cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["GET"],
                           allow_headers=["X-API-Key", "Content-Type"])

    _install_error_handlers(app)
    app.include_router(v1.router)
    app.include_router(monitor.router)
    app.mount("/static", StaticFiles(directory=monitor.STATIC_DIR), name="static")
    return app


def _error(status: int, code: str, message: str, details=None) -> JSONResponse:
    body = {"error": {"code": code, "message": message}}
    if details is not None:
        body["error"]["details"] = details
    return JSONResponse(body, status_code=status)


_HTTP_CODES = {400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found",
               405: "method_not_allowed", 413: "payload_too_large", 429: "rate_limited"}


def _install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError):
        return _error(exc.status, exc.code, exc.message, exc.details)

    @app.exception_handler(HTTPException)
    async def _http_error(_: Request, exc: HTTPException):
        return _error(exc.status_code, _HTTP_CODES.get(exc.status_code, "error"), str(exc.detail))

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError):
        details = [{"param": ".".join(str(p) for p in e["loc"][1:]), "message": e["msg"]} for e in exc.errors()]
        return _error(422, "invalid_parameter", "Invalid request parameters", details)

    @app.exception_handler(Exception)
    async def _unexpected(_: Request, exc: Exception):
        log.exception("Unhandled error")
        return _error(500, "internal_error", "Internal server error")


def __getattr__(name: str):
    # Makes `uvicorn app.main:app` work, without reading the config when this module is only imported (e.g. in tests)
    if name == "app":
        global app
        app = create_app()
        return app
    raise AttributeError(name)
