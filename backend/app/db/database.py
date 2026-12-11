from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.exc import ProgrammingError

from app.config import Settings


def create_database(settings: Settings) -> tuple[Engine, sessionmaker[Session]]:
    engine = create_engine(
        settings.database_url.get_secret_value(),
        pool_pre_ping=True,
        pool_recycle=1800,
        hide_parameters=True,
        connect_args={"connect_timeout": 5, "options": "-c timezone=UTC -c statement_timeout=15000"},
    )
    return engine, sessionmaker(engine, expire_on_commit=False)


def check_database(engine: Engine) -> None:
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))


def database_error_hint(error: Exception) -> str | None:
    if isinstance(error, ProgrammingError) and getattr(error.orig, "sqlstate", None) in {"42703", "42P01"}:
        return "Database schema is outdated. Run: alembic upgrade head"
    return None
