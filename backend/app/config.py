from functools import lru_cache
import os
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from sqlalchemy.engine import make_url


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True)

    database_url: SecretStr
    telegram_bot_token: SecretStr = SecretStr("")
    admin_api_key: SecretStr = SecretStr("")
    app_env: str = "development"
    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)
    log_level: str = "INFO"
    log_message_content: bool = False
    conversation_history_limit: int = Field(default=20, ge=1, le=100)
    openai_api_key: SecretStr = SecretStr("")
    openai_model: str = Field(default="gpt-6.1-terra", min_length=1)
    openai_timeout_seconds: float = Field(default=45, ge=5, le=120)
    openai_max_output_tokens: int = Field(default=4096, ge=512, le=8192)
    memory_context_limit: int = Field(default=24, ge=1, le=60)
    ai_context_char_limit: int = Field(default=24000, ge=4000, le=60000)
    default_timezone: str = "Asia/Kolkata"
    worker_name: str = Field(default="nexus-worker", min_length=1, max_length=100)
    worker_poll_seconds: float = Field(default=5, ge=1, le=60)
    worker_lease_seconds: int = Field(default=120, ge=90, le=600)
    worker_max_attempts: int = Field(default=5, ge=1, le=10)
    worker_health_max_age_seconds: int = Field(default=120, ge=60, le=600)
    max_pending_tasks_per_user: int = Field(default=100, ge=1, le=1000)
    document_max_bytes: int = Field(default=5_000_000, ge=1024, le=20_000_000)
    document_max_chars: int = Field(default=20000, ge=1000, le=40000)

    @field_validator("default_timezone")
    @classmethod
    def valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("DEFAULT_TIMEZONE must be an IANA timezone") from None
        return value

    @field_validator("database_url")
    @classmethod
    def postgres_only(cls, value: SecretStr) -> SecretStr:
        try:
            url = make_url(value.get_secret_value())
            valid = url.drivername == "postgresql+psycopg" and bool(url.database)
        except Exception:
            valid = False
        if not valid:
            raise ValueError("DATABASE_URL must be a postgresql+psycopg URL with a database name")
        return value

    @field_validator("log_level")
    @classmethod
    def valid_level(cls, value: str) -> str:
        value = value.upper()
        if value not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("Invalid LOG_LEVEL")
        return value

    def require_api(self) -> None:
        if not self.admin_api_key.get_secret_value().strip():
            raise RuntimeError("ADMIN_API_KEY is required for the API")

    def require_bot(self) -> None:
        token = self.telegram_bot_token.get_secret_value()
        prefix, separator, suffix = token.partition(":")
        if not separator or not prefix.isdigit() or not suffix.strip():
            raise RuntimeError("A valid TELEGRAM_BOT_TOKEN is required for the polling worker")


@lru_cache
def get_settings() -> Settings:
    load_dotenv()
    values = {name: os.environ[name.upper()] for name in Settings.model_fields if name.upper() in os.environ}
    try:
        return Settings(**values)
    except ValueError:
        # Pydantic's default validation errors may include a credential-bearing input.
        raise RuntimeError("Invalid configuration; check required environment variables and .env.example") from None
