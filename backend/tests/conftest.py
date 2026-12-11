import os
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
from dotenv import dotenv_values
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
from telebot.types import Message

from app.config import Settings
from app.db.base import Base
import app.models  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]


def validate_test_url(raw: str, development_url: str | None) -> None:
    url = make_url(raw)
    if url.drivername != "postgresql+psycopg" or not (url.database or "").endswith("_test"):
        raise ValueError("TEST_DATABASE_URL must use psycopg and a database name ending in _test")
    if development_url and make_url(development_url).database == url.database:
        raise ValueError("Test and development databases must have different names")


@pytest.fixture
def settings():
    return Settings(database_url="postgresql+psycopg://nexus:testing@127.0.0.1:55432/nexus_test",
                    admin_api_key="test-admin-key", telegram_bot_token="123456:fake-for-tests-only")


@pytest.fixture
def telegram_message():
    def make(message_id=1, user_id=101, text_content="Hello Nexus", **payload):
        raw = {"message_id": message_id, "date": 1760000000 + message_id,
               "from": {"id": user_id, "is_bot": False, "first_name": "Test", "username": "tester"},
               "chat": {"id": user_id, "type": "private"}}
        if text_content is not None:
            raw["text"] = text_content
        raw.update(payload)
        return Message.de_json(raw)
    return make


@pytest.fixture(scope="session")
def pg_engine():
    raw = os.getenv("TEST_DATABASE_URL")
    if not raw:
        pytest.skip("Set TEST_DATABASE_URL to an isolated PostgreSQL database ending in _test")
    development_url = os.getenv("DATABASE_URL") or dotenv_values(ROOT / ".env").get("DATABASE_URL")
    validate_test_url(raw, development_url)
    schema = "nexus_test_" + uuid4().hex
    admin_engine = create_engine(raw, connect_args={"connect_timeout": 5})
    with admin_engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(raw, connect_args={"connect_timeout": 5,
                            "options": f"-c search_path={schema} -c timezone=UTC -c statement_timeout=15000"})
    try:
        config = Config(str(ROOT / "alembic.ini"))
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
        yield engine
    finally:
        engine.dispose()
        with admin_engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin_engine.dispose()


@pytest.fixture
def sessions(pg_engine):
    with pg_engine.begin() as connection:
        for table in reversed(Base.metadata.sorted_tables):
            connection.execute(table.delete())
    return sessionmaker(pg_engine, expire_on_commit=False)
