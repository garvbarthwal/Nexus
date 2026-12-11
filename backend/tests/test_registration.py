import json
import logging
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from app.bot.handlers import register_handlers
from app.bot.client import create_bot
from app.main import create_app
from app.models import Message
from app.repositories.message_repository import MessageRepository
from app.repositories.user_repository import UserRepository
from app.services.message_service import MessageService
from app.services.response_service import ResponseService
from tests.test_integration import incoming

pytestmark = pytest.mark.integration


def complete_profile(service, user_id=101):
    for number, text in enumerate(("/start", "Garv", "Pune", "Male"), start=1):
        service.process(incoming(number, user_id=user_id, content=text))


def test_registration_survives_restart_and_duplicate_delivery(sessions, settings):
    responses = ResponseService()
    responses.generate_turn = Mock(side_effect=AssertionError("Registration must not call AI"))
    service = MessageService(sessions, settings, responses)
    start = service.process(incoming(1, content="/start"))
    assert [message.kind for message in start] == ["welcome", "registration_name"]
    assert "Tell me your name" in start[1].text
    name = incoming(2, content="Garv")
    assert "address" in service.process(name)[0].text
    assert service.process(name) == []
    restarted = MessageService(sessions, settings, responses)
    assert "address" in restarted.process(incoming(3, content="/start"))[1].text
    assert "gender" in restarted.process(incoming(4, content="Pune"))[0].text
    assert "profile is saved" in restarted.process(incoming(5, content="Male"))[0].text
    responses.generate_turn.assert_not_called()
    with sessions() as session:
        user = UserRepository(session).by_telegram_id(101)
        assert (user.display_name, user.address, user.gender) == ("Garv", "Pune", "Male")
        assert user.registration_step is None and user.registration_completed_at is not None
    assert len(restarted.process(incoming(6, content="/start"))) == 1
    assert "Name: Garv" in restarted.process(incoming(7, content="/profile"))[0].text


def test_optional_fields_and_commands_during_registration(sessions, settings):
    service = MessageService(sessions, settings)
    service.process(incoming(1, content="/start"))
    service.process(incoming(3, content="Garv"))
    assert "/register" in service.process(incoming(4, content="/help"))[0].text
    service.process(incoming(5, content="Skip"))
    service.process(incoming(6, content="/skip"))
    with sessions() as session:
        user = UserRepository(session).by_telegram_id(101)
        assert user.display_name == "Garv" and user.address is None and user.gender is None
        assert user.registration_completed_at is not None


@pytest.mark.parametrize("content,extra", [(" " , {}), ("x" * 101, {}),
    ("Forwarded name", {"attachment_metadata": {"forward_origin": {"type": "user"}}})])
def test_invalid_form_answers_do_not_advance(sessions, settings, content, extra):
    service = MessageService(sessions, settings)
    service.process(incoming(1, content="/start"))
    reply = service.process(incoming(2, content=content, **extra))[0]
    assert reply.kind == "registration_name"
    with sessions() as session:
        user = UserRepository(session).by_telegram_id(101)
        assert user.registration_step == "name" and user.display_name is None


def test_existing_users_can_edit_and_cancel_form(sessions, settings):
    service = MessageService(sessions, settings)
    complete_profile(service)
    service.process(incoming(5, content="/register"))
    service.process(incoming(6, content="New name", first_name="Telegram name"))
    service.process(incoming(7, content="Finish later", first_name="Telegram name"))
    with sessions() as session:
        user = UserRepository(session).by_telegram_id(101)
        assert user.display_name == "New name" and user.first_name == "Telegram name"
        assert user.registration_step is None and user.address == "Pune"
    assert service.process(incoming(8, content="Hello"))[0].kind == "reply"


def test_profile_isolation_clear_and_admin_api(sessions, settings):
    service = MessageService(sessions, settings)
    complete_profile(service)
    service.process(incoming(1, user_id=202, content="/start"))
    other = service.process(incoming(2, user_id=202, content="/profile"))[0]
    assert "Garv" not in other.text and "Pune" not in other.text
    with sessions() as session:
        user_id = UserRepository(session).by_telegram_id(101).id
    with TestClient(create_app(settings, sessions)) as client:
        assert client.get(f"/api/v1/users/{user_id}").status_code == 401
        response = client.get(f"/api/v1/users/{user_id}", headers={"X-Admin-API-Key": "test-admin-key"})
        assert response.json()["display_name"] == "Garv" and response.json()["address"] == "Pune"
    confirmation = service.process(incoming(5, content="/clear"))[0]
    with pytest.raises(PermissionError):
        service.confirm_clear(confirmation.id, 202, 101)
    service.confirm_clear(confirmation.id, 101, 101)
    with sessions() as session:
        user = UserRepository(session).by_telegram_id(101)
        assert user.display_name is user.address is user.gender is user.registration_completed_at is None
        other = UserRepository(session).by_telegram_id(202)
        assert other is not None and other.registration_completed_at is None


def test_registration_excluded_from_ai_history_and_content_logs(sessions, settings, caplog):
    responses = ResponseService()
    responses.generate_response = Mock(return_value="A normal reply")
    service = MessageService(sessions, settings.model_copy(update={"log_message_content": True}), responses)
    with caplog.at_level(logging.INFO, logger="nexus.pipeline"):
        complete_profile(service)
    records = [record for record in caplog.records if record.name == "nexus.pipeline"]
    assert records and all("content" not in record.fields for record in records)
    service.process(incoming(5, content="Hello"))
    assert responses.generate_response.call_args.args[2] == []
    with sessions() as session:
        inputs = list(session.scalars(select(Message).where(Message.role == "user", Message.content == "Pune")))
        assert inputs[0].message_metadata["kind"] == "registration_input"


def test_registration_transaction_rolls_back_when_reply_cannot_be_saved(sessions, settings, monkeypatch):
    service = MessageService(sessions, settings)
    service.process(incoming(1, content="/start"))
    monkeypatch.setattr(MessageRepository, "save_outgoing", Mock(side_effect=RuntimeError("storage failure")))
    with pytest.raises(RuntimeError):
        service.process(incoming(2, content="Garv"))
    with sessions() as session:
        user = UserRepository(session).by_telegram_id(101)
        assert user.display_name is None and user.registration_step == "name"


def test_telegram_form_keyboard_roundtrip(sessions, settings, telegram_message):
    service = MessageService(sessions, settings)
    bot = create_bot(settings)
    bot.send_message = Mock(side_effect=[Mock(message_id=900 + n) for n in range(5)])
    register_handlers(bot, service)
    for number, content in enumerate(("/start", "Skip", "Skip", "Skip"), start=1):
        bot.process_new_messages([telegram_message(message_id=number, text_content=content)])
    assert bot.send_message.call_count == 5
    for call in bot.send_message.call_args_list[1:4]:
        keyboard = json.loads(call.kwargs["reply_markup"].to_json())
        labels = [button["text"] for row in keyboard["keyboard"] for button in row]
        assert "Skip" in labels and "Finish later" in labels
        assert not any(label.startswith("/") for label in labels)
    gender_keyboard = json.loads(bot.send_message.call_args_list[3].kwargs["reply_markup"].to_json())
    assert any(button["text"] == "Non-binary" for row in gender_keyboard["keyboard"] for button in row)
    assert json.loads(bot.send_message.call_args.kwargs["reply_markup"].to_json())["keyboard"] == [[{"text": "View profile"}]]
    with sessions() as session:
        user = UserRepository(session).by_telegram_id(101)
        assert user.display_name is user.address is user.gender is None
        assert user.registration_completed_at is not None and user.registration_step is None


@pytest.mark.parametrize("button,attribute,value", [
    ("Edit name", "display_name", "Garv Barthwal"),
    ("Edit address", "address", "Dehradun"),
    ("Edit gender", "gender", "Prefer not to say"),
])
def test_update_individual_field_survives_restart_and_is_isolated(sessions, settings, button, attribute, value):
    service = MessageService(sessions, settings)
    complete_profile(service)
    complete_profile(service, user_id=202)
    assert service.process(incoming(5, content="View profile"))[0].kind == "registration_profile"
    prompt = service.process(incoming(6, content=button))[0]
    assert prompt.kind.startswith("registration_edit_")
    restarted = MessageService(sessions, settings)
    assert restarted.process(incoming(7, content="/start"))[1].kind == prompt.kind
    request = incoming(8, content=value)
    reply = restarted.process(request)[0]
    assert "is updated" in reply.text and reply.kind == "registration_profile"
    assert restarted.process(request) == []
    with sessions() as session:
        user = UserRepository(session).by_telegram_id(101)
        other = UserRepository(session).by_telegram_id(202)
        expected = {"display_name": "Garv", "address": "Pune", "gender": "Male"}
        for field, original in expected.items():
            assert getattr(user, field) == (value if field == attribute else original)
            assert getattr(other, field) == original
        assert user.registration_step is None and user.registration_completed_at is not None
    assert restarted.process(incoming(9, content="hello"))[0].kind == "reply"


@pytest.mark.parametrize("action", ["Skip", "Cancel edit", "/profile"])
def test_exit_single_field_edit_keeps_saved_value(sessions, settings, action):
    service = MessageService(sessions, settings)
    complete_profile(service)
    service.process(incoming(5, content="Edit address"))
    assert service.process(incoming(6, content=action))[0].kind == "registration_profile"
    with sessions() as session:
        user = UserRepository(session).by_telegram_id(101)
        assert user.address == "Pune" and user.registration_step is None


def test_profile_edit_buttons_roundtrip(sessions, settings, telegram_message):
    service = MessageService(sessions, settings)
    complete_profile(service)
    bot = create_bot(settings)
    bot.send_message = Mock(side_effect=[Mock(message_id=900 + n) for n in range(3)])
    register_handlers(bot, service)
    for number, content in enumerate(("/profile", "Edit address", "New address"), start=5):
        bot.process_new_messages([telegram_message(message_id=number, text_content=content)])
    for index in (0, 2):
        keyboard = json.loads(bot.send_message.call_args_list[index].kwargs["reply_markup"].to_json())
        assert [button["text"] for row in keyboard["keyboard"] for button in row] == ["Edit name", "Edit address", "Edit gender"]
    with sessions() as session:
        assert UserRepository(session).by_telegram_id(101).address == "New address"
