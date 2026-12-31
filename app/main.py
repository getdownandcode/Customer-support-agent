import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from app.agent.llm import LLMConfigurationError, LLMError, LLMRequestError
from app.api import admin, chat, orders
from app.config import PROJECT_ROOT, get_settings
from app.db import get_engine, init_db
from app.rag.ingest import EmbeddingError, ingest_policies

logger = logging.getLogger(__name__)
WEB_DIR = PROJECT_ROOT / "web"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    engine = get_engine()
    init_db(engine)
    if get_settings().embedding_api_key.get_secret_value().strip():
        try:
            with Session(engine) as session, session.begin():
                ingest_policies(session=session)
        except EmbeddingError:
            # Keep orders and admin usable during a hosted embedding outage.
            logger.warning("Policy indexing unavailable; retry with the ingestion command.")
    yield


def health() -> JSONResponse:
    try:
        with get_engine().connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception:
        return JSONResponse({"status": "unavailable", "database": "unavailable"}, status_code=503)
    return JSONResponse({"status": "ok", "database": "ok"})


def create_app() -> FastAPI:
    app = FastAPI(title="QuickBite Support", version="0.1.0", lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, _error: RequestValidationError):
        return JSONResponse({"detail": "Invalid request. Check the supplied fields."}, 422)

    @app.exception_handler(HTTPException)
    async def http_error(_request: Request, error: HTTPException):
        return JSONResponse({"detail": str(error.detail)}, error.status_code, headers=error.headers)

    @app.exception_handler(LLMError)
    async def llm_error(_request: Request, error: LLMError):
        logger.warning("Support chat unavailable (%s).", type(error).__name__)
        if isinstance(error, LLMRequestError) and error.status_code == 429:
            seconds = error.retry_after if error.retry_after is not None else 30
            return JSONResponse(
                {"detail": f"Support chat is busy. Please retry in {seconds} seconds."},
                503,
                headers={"Retry-After": str(seconds)},
            )
        status = 503 if isinstance(error, LLMConfigurationError) else 502
        return JSONResponse(
            {"detail": "Support chat is temporarily unavailable. Please retry."}, status
        )

    @app.exception_handler(SQLAlchemyError)
    async def database_error(_request: Request, error: SQLAlchemyError):
        logger.warning("Support data unavailable (%s).", type(error).__name__)
        return JSONResponse(
            {"detail": "Support data is temporarily unavailable. Please retry."}, 503
        )

    app.add_api_route("/health", health, methods=["GET"])
    app.include_router(chat.router)
    app.include_router(orders.router)
    app.include_router(admin.router)

    @app.get("/admin", include_in_schema=False)
    def admin_page() -> FileResponse:
        return FileResponse(WEB_DIR / "admin.html")

    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app


app = create_app()
