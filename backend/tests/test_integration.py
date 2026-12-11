from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import logging
from unittest.mock import Mock
from uuid import uuid4

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.autogenerate import compare_metadata
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, inspect, select

from app.bot.client import TelegramSender, create_bot
from app.bot.handlers import register_handlers
from app.bot.normalization import normalize_message
from app.db.base import Base
from app.main import create_app
from app.models import User, Conversation, Message
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.user_repository import UserRepository
from app.schemas.message import IncomingMessage
from app.services.message_service import MessageService, WELCOME
from app.services.response_service import ResponseService
from tests.conftest import ROOT

pytestmark = pytest.mark.integration


@pytest.fixture
def service(sessions, settings):
    return MessageService(sessions, settings)


def incoming(message_id=1, user_id=101, content="hello", **kwargs):
    return IncomingMessage(telegram_user_id=user_id, telegram_chat_id=user_id, telegram_message_id=message_id,
                           content_type="text", content=content, timestamp=datetime.now(timezone.utc), **kwargs)


def test_registration_repeated_start_and_profile_update(service, sessions):
    first = service.process(incoming(1, content="/start", username="old"))
    second = service.process(incoming(2, content="/start", username="new"))
    assert first[0].text == second[0].text
    assert first[0].text.startswith(WELCOME)
    assert len(first) == len(second) == 2
    assert first[0].kind == "welcome"
    assert "Tell me your name" in first[1].text
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(User)) == 1
        assert session.scalar(select(func.count()).select_from(Conversation)) == 1
        user = UserRepository(session).by_telegram_id(101)
        assert user.username == "new"
        assert user.updated_at >= user.created_at
        conversation = ConversationRepository(session).by_chat_id(101)
        assert conversation.user_id == user.id
        rows, total = MessageRepository(session).page(conversation.id, 20, 0)
        assert total == 6
        assert [row.role for row in rows].count("user") == 2


def test_persistence_delivery_and_duplicate_protection(service, sessions):
    request = incoming()
    response = service.process(request)[0]
    assert service.process(request) == []
    with sessions() as session:
        row = session.get(Message, response.id)
        assert row.delivery_status == "pending"
        assert row.telegram_message_id is None
    service.mark_delivery(response.id, "sent", 900)
    with sessions() as session:
        row = session.get(Message, response.id)
        assert row.delivery_status == "sent"
        assert row.telegram_message_id == 900
        assert session.scalar(select(func.count()).select_from(Message)) == 2


def test_concurrent_duplicate_and_registration(service, sessions):
    request = incoming()
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(service.process, [request] * 4))
    assert sum(len(result) for result in results) == 1
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(User)) == 1
        assert session.scalar(select(func.count()).select_from(Message)) == 2


def test_history_is_bounded_ordered_and_nonrecursive(service, sessions):
    for number in range(1, 16):
        message = incoming(number, content=f"message {number}")
        message.timestamp = datetime(2020, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=number)
        service.process(message)
    with sessions() as session:
        conversation = ConversationRepository(session).by_chat_id(101)
        history = MessageRepository(session).recent(conversation.id, 10)
        assert [row.content for row in history] == [f"message {number}" for number in range(6, 16)]
        page, total = MessageRepository(session).page(conversation.id, 3, 2)
        assert total == 30 and len(page) == 3
        assert [row.created_at for row in page] == sorted(row.created_at for row in page)
    response = service.process(incoming(30, content="/history"))[0]
    assert "message 15" in response.text and "You: message 1\n" not in response.text
    service.mark_delivery(response.id, "sent", 901)
    next_response = service.process(incoming(31, content="/history"))[0]
    assert next_response.text.count("Your latest messages") == 1


def test_response_context_contains_internal_ids_and_chronological_history(sessions, settings):
    responses = ResponseService()
    responses.generate_response = Mock(return_value="placeholder")
    service = MessageService(sessions, settings, responses)
    for number in range(1, 25):
        service.process(incoming(number))
    user, normalized, history = responses.generate_response.call_args.args
    assert normalized.user_id == user.id
    assert normalized.conversation_id
    assert len(history) == settings.conversation_history_limit
    assert [row.created_at for row in history] == sorted(row.created_at for row in history)


def test_attachment_jsonb_and_statistics(service, sessions, telegram_message):
    raw = telegram_message(text_content=None, document={"file_id": "pdf", "file_unique_id": "unique",
                           "file_name": "report.pdf", "mime_type": "application/pdf", "file_size": 123}, caption="Read later")
    response = service.process(normalize_message(raw))[0]
    service.mark_delivery(response.id, "sent", 901)
    with sessions() as session:
        conversation = ConversationRepository(session).by_chat_id(101)
        row = MessageRepository(session).by_telegram_id(conversation.id, 1)
        assert row.file_id == "pdf" and row.caption == "Read later"
        assert row.message_metadata["attachment"]["mime_type"] == "application/pdf"
        assert MessageRepository(session).counts(conversation.id) == {
            "incoming_messages": 1, "assistant_messages": 1, "received_attachments": 1}
    # Counts remain available to the admin API, but not through Telegram commands.
    rejected = service.process(incoming(2, content="/stats"))[0]
    assert rejected.text == "Unknown command. Use /help to see available commands."
    help_reply = service.process(incoming(3, content="/help"))[0]
    assert "/stats" not in help_reply.text


def test_old_stats_responses_are_not_exposed_in_telegram_history(service, sessions):
    service.process(incoming(1))
    with sessions.begin() as session:
        conversation = ConversationRepository(session).by_chat_id(101)
        old_stats = MessageRepository(session).save_outgoing(conversation.id, "Incoming messages: 999", {"kind": "stats"})
        old_stats.delivery_status = "sent"
    history = service.process(incoming(2, content="/history"))[0]
    assert "Incoming messages: 999" not in history.text


def test_user_isolation_and_authorized_clear(service, sessions):
    service.process(incoming(1, user_id=101, content="first user's secret"))
    service.process(incoming(1, user_id=202, content="second user's secret"))
    response = service.process(incoming(2, content="/history"))[0]
    assert "second user's secret" not in response.text
    confirmation = service.process(incoming(3, content="/clear"))[0]
    with pytest.raises(PermissionError):
        service.confirm_clear(confirmation.id, 202, 101)
    with pytest.raises(PermissionError):
        service.confirm_clear(confirmation.id, 101, 202)
    result = service.confirm_clear(confirmation.id, 101, 101)
    assert "deleted" in result[0].text
    with sessions() as session:
        first = ConversationRepository(session).by_chat_id(101)
        second = ConversationRepository(session).by_chat_id(202)
        rows, total = MessageRepository(session).page(first.id, 100, 0)
        assert total == 1 and rows[0].message_metadata["kind"] == "clear_result"
        assert MessageRepository(session).page(second.id, 100, 0)[1] == 2
        assert session.scalar(select(func.count()).select_from(User)) == 2
    with pytest.raises(PermissionError):
        service.confirm_clear(confirmation.id, 101, 101)


def test_cancel_and_expired_clear(service, sessions):
    confirmation = service.process(incoming(1, content="/clear"))[0]
    service.confirm_clear(confirmation.id, 101, 101, cancel=True)
    with pytest.raises(PermissionError):
        service.confirm_clear(confirmation.id, 101, 101)
    expired = service.process(incoming(2, content="/clear"))[0]
    with sessions.begin() as session:
        row = session.get(Message, expired.id)
        row.message_metadata = {**row.message_metadata, "expires_at": "2000-01-01T00:00:00+00:00"}
    with pytest.raises(PermissionError, match="expired"):
        service.confirm_clear(expired.id, 101, 101)


def test_incoming_survives_response_generation_failure(sessions, settings):
    responses = ResponseService()
    responses.generate_response = Mock(side_effect=RuntimeError("failure"))
    with pytest.raises(RuntimeError):
        MessageService(sessions, settings, responses).process(incoming())
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(Message)) == 1
        assert session.scalar(select(func.count()).select_from(User)) == 1
        stored = session.scalar(select(Message))
        assert stored.role == "user" and stored.message_metadata["response_state"] == "generating"


def test_mocked_telegram_round_trip(service, sessions, settings, telegram_message):
    bot = create_bot(settings)
    bot.send_message = Mock(side_effect=[Mock(message_id=900), Mock(message_id=901)])
    register_handlers(bot, service)
    request = telegram_message(text_content="/start")
    bot.process_new_messages([request, request])
    assert bot.send_message.call_count == 2
    assert bot.send_message.call_args_list[0].args[1] == WELCOME
    assert "Tell me your name" in bot.send_message.call_args_list[1].args[1]
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(Message)) == 3
        rows = list(session.scalars(select(Message).where(Message.role == "assistant")))
        assert all(row.delivery_status == "sent" for row in rows)
        assert {row.telegram_message_id for row in rows} == {900, 901}


def test_failed_outgoing_is_persisted(service, sessions):
    bot = Mock()
    bot.send_message.side_effect = TimeoutError("ambiguous failure")
    outgoing = service.process(incoming())
    TelegramSender(bot, service).deliver(outgoing)
    with sessions() as session:
        row = session.get(Message, outgoing[0].id)
        assert row.delivery_status == "failed"
        assert row.telegram_message_id is None
        assert row.message_metadata["delivery_error"] == "delivery_unknown"


def test_message_content_logging_is_explicit(sessions, settings):
    records = []
    class Collector(logging.Handler):
        def emit(self, record):
            records.append(record)
    logger = logging.getLogger("nexus.pipeline")
    original_level = logger.level
    collector = Collector()
    logger.addHandler(collector)
    logger.setLevel(logging.INFO)
    try:
        MessageService(sessions, settings).process(incoming(1, content="private test content"))
        assert "private test content" not in str(records[-1].fields)
        assert "telegram_user_id" not in records[-1].fields
        MessageService(sessions, settings.model_copy(update={"log_message_content": True})).process(
            incoming(2, content="visible test content"))
        assert records[-1].fields["content"] == "visible test content"
    finally:
        logger.removeHandler(collector)
        logger.setLevel(original_level)


def test_authorized_api_pagination_and_not_found(service, sessions, settings):
    service.process(incoming(1, user_id=101))
    service.process(incoming(1, user_id=202))
    headers = {"X-Admin-API-Key": settings.admin_api_key.get_secret_value()}
    with TestClient(create_app(settings, sessions)) as client:
        assert client.get("/health").json() == {"status": "ok", "database": "connected"}
        assert client.get("/docs").status_code == 200
        page = client.get("/api/v1/users?limit=1&offset=0", headers=headers).json()
        assert page["total"] == 2 and len(page["items"]) == 1
        user_id = page["items"][0]["id"]
        assert client.get(f"/api/v1/users/{user_id}", headers=headers).status_code == 200
        conversations = client.get(f"/api/v1/users/{user_id}/conversations", headers=headers).json()
        conversation_id = conversations["items"][0]["id"]
        messages = client.get(f"/api/v1/conversations/{conversation_id}/messages?limit=1", headers=headers).json()
        assert messages["total"] == 2 and len(messages["items"]) == 1
        assert "metadata" in messages["items"][0]
        assert "message_metadata" not in messages["items"][0]
        stats = client.get(f"/api/v1/conversations/{conversation_id}/stats", headers=headers).json()
        assert stats["incoming_messages"] == 1
        assert client.get(f"/api/v1/users/{uuid4()}", headers=headers).status_code == 404
        assert client.get(f"/api/v1/conversations/{uuid4()}/messages", headers=headers).status_code == 404
        assert client.get("/api/v1/users?limit=101", headers=headers).status_code == 422
        assert client.get("/api/v1/users?offset=-1", headers=headers).status_code == 422


def test_migration_matches_models_and_round_trip(pg_engine):
    config = Config(str(ROOT / "alembic.ini"))
    with pg_engine.begin() as connection:
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []
        config.attributes["connection"] = connection
        command.downgrade(config, "base")
        assert set(inspect(connection).get_table_names()) == {"alembic_version"}
        command.upgrade(config, "head")
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []
