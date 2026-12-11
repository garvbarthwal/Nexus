from unittest.mock import Mock
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from requests.exceptions import Timeout
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from telebot.apihelper import ApiTelegramException

from app.bot.client import TelegramSender, create_bot
from app.bot.handlers import register_handlers
from app.bot.normalization import normalize_message
from app.config import Settings, get_settings
from app.main import create_app
from app.schemas.message import NormalizedMessage
from app.services.formatting import split_text
from app.services.message_service import OutgoingMessage
from app.services.response_service import ResponseService
from tests.conftest import validate_test_url


def test_response_service_accepts_normalized_data(telegram_message):
    incoming = normalize_message(telegram_message())
    normalized = NormalizedMessage(**incoming.model_dump(), user_id=uuid4(), conversation_id=uuid4())
    assert "stored successfully" in ResponseService().generate_response(Mock(), normalized, [])
    document = normalized.model_copy(update={"content_type": "document"})
    assert ResponseService().generate_response(Mock(), document, []) == "Your document has been registered successfully."


def test_unicode_splitting():
    original = ("🙂 hello\n" * 3000)
    chunks = split_text(original)
    assert "".join(chunks) == original
    assert all(len(chunk.encode("utf-16-le")) // 2 <= 4000 for chunk in chunks)


def test_outgoing_success_and_ambiguous_failure():
    bot, service = Mock(), Mock()
    outgoing = OutgoingMessage(uuid4(), 101, "hello", "reply")
    bot.send_message.return_value.message_id = 42
    sender = TelegramSender(bot, service)
    sender.deliver([outgoing])
    service.mark_delivery.assert_called_once_with(outgoing.id, "sent", telegram_message_id=42)
    bot.reset_mock()
    service.reset_mock()
    bot.send_message.side_effect = Timeout("secret URL must not be logged")
    sender.deliver([outgoing])
    assert bot.send_message.call_count == 1
    service.mark_delivery.assert_called_once_with(outgoing.id, "failed", error="delivery_unknown")


def test_rate_limit_retry_and_no_retry_for_ambiguous_500():
    bot, service, sleep = Mock(), Mock(), Mock()
    limited = ApiTelegramException("sendMessage", Mock(), {"error_code": 429, "description": "Too many", "parameters": {"retry_after": 2}})
    bot.send_message.side_effect = [limited, Mock(message_id=42)]
    sender = TelegramSender(bot, service, sleep=sleep)
    outgoing = OutgoingMessage(uuid4(), 101, "hello", "reply")
    sender.deliver([outgoing])
    sleep.assert_called_once_with(2.1)
    assert bot.send_message.call_count == 2
    bot.reset_mock()
    bot.send_message.side_effect = ApiTelegramException("sendMessage", Mock(), {"error_code": 500, "description": "Unknown"})
    sender.deliver([outgoing])
    assert bot.send_message.call_count == 1


@pytest.mark.parametrize("retry_after,expected_calls", [(1, 3), (60, 1)])
def test_rate_limit_retries_are_bounded(retry_after, expected_calls):
    bot, service = Mock(), Mock()
    bot.send_message.side_effect = ApiTelegramException("sendMessage", Mock(), {
        "error_code": 429, "description": "Too many", "parameters": {"retry_after": retry_after}})
    TelegramSender(bot, service, sleep=Mock()).deliver([OutgoingMessage(uuid4(), 101, "hello", "reply")])
    assert bot.send_message.call_count == expected_calls
    assert service.mark_delivery.call_args.args[1] == "failed"


def test_status_write_failure_does_not_resend():
    bot, service = Mock(), Mock()
    bot.send_message.return_value.message_id = 42
    service.mark_delivery.side_effect = RuntimeError("database unavailable")
    TelegramSender(bot, service).deliver([OutgoingMessage(uuid4(), 101, "hi", "reply")])
    assert bot.send_message.call_count == 1
    assert service.mark_delivery.call_count == 1


def test_command_and_generic_handlers_do_not_double_process(settings, telegram_message):
    bot, service = create_bot(settings), Mock()
    service.process.return_value = []
    register_handlers(bot, service)
    bot.process_new_messages([telegram_message(text_content="/start")])
    assert service.process.call_count == 1
    bot.process_new_messages([telegram_message(message_id=2, text_content=None, future_payload={"value": 1})])
    assert service.process.call_count == 2
    assert service.process.call_args.args[0].content_type == "other"


def test_database_failure_sends_no_success_and_stops_before_ack(settings, telegram_message):
    bot, service = create_bot(settings), Mock()
    bot.send_message, bot.stop_polling = Mock(), Mock()
    service.process.side_effect = OperationalError("", {}, Exception("secret"))
    register_handlers(bot, service)
    bot.process_new_messages([telegram_message()])
    bot.send_message.assert_not_called()
    bot.stop_polling.assert_called_once()


@pytest.mark.parametrize("path", [
    "/api/v1/users", f"/api/v1/users/{uuid4()}", f"/api/v1/users/{uuid4()}/conversations",
    f"/api/v1/conversations/{uuid4()}/messages", f"/api/v1/conversations/{uuid4()}/stats",
])
def test_all_data_endpoints_require_admin_key(settings, path):
    # An unconnected engine ensures unauthorized requests never need the database.
    engine = create_engine(settings.database_url.get_secret_value())
    with TestClient(create_app(settings, sessionmaker(engine))) as client:
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"X-Admin-API-Key": "incorrect"}).status_code == 401
    engine.dispose()


def test_database_health_failure_is_sanitized(settings, monkeypatch):
    engine = create_engine(settings.database_url.get_secret_value())
    def fail(engine):
        raise OperationalError("", {}, Exception("secret password"))
    monkeypatch.setattr("app.main.check_database", fail)
    with TestClient(create_app(settings, sessionmaker(engine))) as client:
        result = client.get("/health")
        assert result.status_code == 503
        assert result.json() == {"status": "unavailable", "database": "unavailable"}
    engine.dispose()


def test_required_configuration_and_default_privacy(settings, monkeypatch):
    assert settings.log_message_content is False
    settings.require_api()
    settings.require_bot()
    with pytest.raises(RuntimeError):
        settings.model_copy(update={"admin_api_key": Settings.model_fields["admin_api_key"].default}).require_api()
    monkeypatch.setenv("DATABASE_URL", "not-a-url-secret")
    get_settings.cache_clear()
    try:
        with pytest.raises(RuntimeError) as error:
            get_settings()
        assert "not-a-url-secret" not in str(error.value)
    finally:
        get_settings.cache_clear()


@pytest.mark.parametrize("test_url,dev_url", [
    ("postgresql+psycopg://localhost/nexus_db", None),
    ("sqlite:///nexus_test", None),
    ("postgresql+psycopg://localhost/nexus_test", "postgresql+psycopg://localhost/nexus_test"),
])
def test_test_database_guard(test_url, dev_url):
    with pytest.raises(ValueError):
        validate_test_url(test_url, dev_url)
