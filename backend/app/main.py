from contextlib import asynccontextmanager
from collections.abc import AsyncIterator
import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.api.routes import router
from app.config import Settings, get_settings
from app.db.database import check_database, create_database
from app.logging import configure_logging
from app.schemas.message import HealthResponse


def create_app(settings: Settings | None = None, sessions: sessionmaker[Session] | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        configured = settings or get_settings()
        configured.require_api()
        configure_logging(configured.log_level)
        engine = None
        application.state.settings = configured
        if sessions is None:
            engine, application.state.sessions = create_database(configured)
        else:
            application.state.sessions = sessions
        application.state.engine = engine or sessions.kw["bind"]
        try:
            yield
        finally:
            if engine is not None:
                engine.dispose()

    application = FastAPI(title="Nexus Backend", version="0.1.0", lifespan=lifespan)
    application.include_router(router)

    @application.exception_handler(SQLAlchemyError)
    async def database_error(request: Request, error: SQLAlchemyError) -> JSONResponse:
        logging.getLogger("nexus.api").error("database_request_failed", extra={"fields": {"error_type": type(error).__name__}})
        return JSONResponse(status_code=503, content={"detail": "Database temporarily unavailable"})

    @application.get("/health", response_model=HealthResponse, responses={503: {"model": HealthResponse}})
    def health(request: Request) -> HealthResponse | JSONResponse:
        try:
            check_database(request.app.state.engine)
        except SQLAlchemyError:
            return JSONResponse(status_code=503, content={"status": "unavailable", "database": "unavailable"})
        return HealthResponse(status="ok", database="connected")

    return application


app = create_app()


if __name__ == "__main__":
    import uvicorn

    settings = get_settings()
    settings.require_api()
    uvicorn.run("app.main:app", host=settings.api_host, port=settings.api_port)
