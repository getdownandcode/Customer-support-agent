import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from app.access import AuthGuard, is_admin_path
from app.agent.llm import LLMError
from app.api import admin, auth, chat, notifications, orders, refunds, requests, support
from app.api.dependencies import require_staff
from app.api.errors import public_error
from app.config import PROJECT_ROOT, get_settings
from app.db import get_engine, init_db
from app.rag.ingest import EmbeddingError, ingest_policies
from app.services.auth import NO_STORE_HEADERS

logger = logging.getLogger(__name__)
WEB_DIR = PROJECT_ROOT / "web" / "dist"


class WebFiles(StaticFiles):
    async def get_response(self, path, scope):
        # Belt-and-suspenders: never serve admin assets through the public static mount.
        if is_admin_path("/" + path):
            return JSONResponse({"detail": "Staff access required."}, 403, headers=NO_STORE_HEADERS)
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Hosted databases are prepared explicitly, never on a cold start or preview build.
    if get_settings().vercel:
        yield
        return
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
    app.add_middleware(AuthGuard)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, _error: RequestValidationError):
        return JSONResponse(
            {"detail": "Invalid request. Check the supplied fields."}, 422, headers=NO_STORE_HEADERS
        )

    @app.exception_handler(HTTPException)
    async def http_error(_request: Request, error: HTTPException):
        return JSONResponse({"detail": str(error.detail)}, error.status_code, headers=error.headers)

    @app.exception_handler(LLMError)
    @app.exception_handler(SQLAlchemyError)
    async def service_error(_request: Request, error: Exception):
        logger.warning("Support unavailable (%s).", type(error).__name__)
        status, detail, retry_after = public_error(error)
        headers = dict(NO_STORE_HEADERS)
        if retry_after is not None:
            headers["Retry-After"] = str(retry_after)
        return JSONResponse({"detail": detail}, status, headers=headers)

    app.add_api_route("/health", health, methods=["GET"])
    app.include_router(auth.router)
    app.include_router(chat.router)
    app.include_router(orders.router)
    app.include_router(refunds.router)
    app.include_router(requests.router)
    app.include_router(notifications.router)
    app.include_router(admin.router)
    app.include_router(support.router)

    @app.get("/admin", include_in_schema=False, dependencies=[Depends(require_staff)])
    @app.get("/admin.html", include_in_schema=False, dependencies=[Depends(require_staff)])
    def admin_page() -> FileResponse:
        return FileResponse(WEB_DIR / "admin.html", headers=NO_STORE_HEADERS)

    @app.get("/admin.js", include_in_schema=False, dependencies=[Depends(require_staff)])
    def admin_script() -> FileResponse:
        return FileResponse(
            WEB_DIR / "admin.js",
            media_type="text/javascript",
            headers=NO_STORE_HEADERS,
        )

    app.mount("/", WebFiles(directory=WEB_DIR, html=True, check_dir=False), name="web")
    return app


app = create_app()
