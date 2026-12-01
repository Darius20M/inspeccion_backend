import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from logging import getLogger

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from starlette.exceptions import HTTPException

from app.api.health import router as health_router
from app.api.v1.router import router as api_router
from app.db.session import get_engine
from app.core.config import get_settings
from app.roles.evaluator.realtime import RealtimeHub

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    hub = RealtimeHub()
    application.state.evaluator_hub = hub
    listener = asyncio.create_task(hub.listen()) if get_settings().realtime_listen_enabled else None
    try:
        yield
    finally:
        if listener:
            listener.cancel()
            await asyncio.gather(listener, return_exceptions=True)
        if get_engine.cache_info().currsize:
            await get_engine().dispose()
            get_engine.cache_clear()


app = FastAPI(title="Inspección Vehicular API", version="0.1.0", lifespan=lifespan)
app.include_router(health_router)
app.include_router(api_router)


@app.exception_handler(SQLAlchemyError)
async def database_error(_: Request, error: SQLAlchemyError) -> JSONResponse:
    # Driver diagnostics can include column values even when bind parameters
    # are hidden by the engine.
    getLogger(__name__).error("Database operation failed (%s)", type(error).__name__)
    unavailable = isinstance(error, OperationalError)
    return JSONResponse(
        status_code=503 if unavailable else 500,
        content={"code": "DATABASE_UNAVAILABLE" if unavailable else "DATABASE_ERROR"},
        headers={"Cache-Control": "no-store"},
    )


@app.exception_handler(HTTPException)
async def http_error(_: Request, error: HTTPException) -> JSONResponse:
    body = error.detail if isinstance(error.detail, dict) else {"detail": error.detail}
    if body.get("code") == "EMAIL_NOT_VERIFIED":
        body = {**body, "next_action": "verify_email"}
    return JSONResponse(status_code=error.status_code, content=body,
                        headers={"Cache-Control": "no-store", **(error.headers or {})})


@app.exception_handler(RequestValidationError)
async def invalid_input(_: Request, error: RequestValidationError) -> JSONResponse:
    return JSONResponse(
        status_code=422, headers={"Cache-Control": "no-store"},
        content={"code": "INVALID_INPUT", "errors": [
            {"field": [*issue["loc"]], "type": issue["type"]} for issue in error.errors()
        ]},
    )
