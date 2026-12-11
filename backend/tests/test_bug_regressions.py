from concurrent.futures import ThreadPoolExecutor
from threading import Event
import json
from unittest.mock import Mock

import pytest
from sqlalchemy import select

from app.models import Message
from app.repositories.memory_repository import MemoryRepository
from app.repositories.user_repository import UserRepository
from app.schemas.memory import GeneratedTurn, MemoryFact
from app.services.message_service import MessageService
from app.services.openai_response_service import OpenAIResponseService
from tests.test_integration import incoming
from tests.test_memory import remembering_service
from tests.test_registration import complete_profile

pytestmark = pytest.mark.integration


def test_registered_name_is_known_without_provider_and_after_restart(sessions, settings):
    complete_profile(MessageService(sessions, settings))
    client = Mock()
    client.responses.parse.side_effect = AssertionError("No AI needed for this saved value")
    restarted = MessageService(sessions, settings, OpenAIResponseService(settings, client))
    assert restarted.process(incoming(5, content="What's my name?"))[0].text == "Your name is Garv."
    client.responses.parse.assert_not_called()


def test_ai_gets_only_profile_name_and_no_registration_details(sessions, settings):
    complete_profile(MessageService(sessions, settings))
    client = Mock()
    client.responses.parse.return_value = Mock(status="completed", output_parsed=GeneratedTurn(reply="Hello Garv", facts=[]))
    MessageService(sessions, settings, OpenAIResponseService(settings, client)).process(incoming(5, content="Who am I?"))
    payload = json.loads(client.responses.parse.call_args.kwargs["input"][0]["content"])
    assert payload["profile"] == {"name": "Garv"}
    assert "Pune" not in str(payload) and "Male" not in str(payload)
    assert not payload["history"]


def test_profile_edit_overrides_old_memory_even_with_same_second_timestamps(sessions, settings):
    service, _ = remembering_service(sessions, settings)
    first = incoming(1, content="My name is Old")
    service.process(first)
    service.process(incoming(2, content="Edit name"))
    service.process(incoming(3, content="New").model_copy(update={"timestamp": first.timestamp}))
    assert service.process(incoming(4, content="What is my name?"))[0].text == "Your name is New."
    with sessions.begin() as session:
        user = UserRepository(session).by_telegram_id(101)
        old = session.scalar(select(Message).where(Message.telegram_message_id == 1))
        fact = MemoryFact(subject="user", relation="name", object="Old", source_message_id=old.id, evidence=old.content)
        assert MemoryRepository(session).apply(user.id, [fact], {old.id}) == 0
        assert MemoryRepository(session).count(user.id) == 0
    correction = incoming(5, content="My name is Latest").model_copy(update={"timestamp": first.timestamp})
    service.process(correction)
    assert "Name: Latest" in service.process(incoming(6, content="/profile"))[0].text


def test_profile_menu_closes_form_before_normal_chat(sessions, settings):
    service = MessageService(sessions, settings)
    service.process(incoming(1, content="/start"))
    service.process(incoming(2, content="/profile"))
    assert service.process(incoming(3, content="hello there"))[0].kind == "reply"
    with sessions() as session:
        user = UserRepository(session).by_telegram_id(101)
        assert user.display_name is None and user.registration_step is None


def test_name_sentences_are_not_silently_saved(sessions, settings):
    service = MessageService(sessions, settings)
    service.process(incoming(1, content="/start"))
    assert "just your name" in service.process(incoming(2, content="My name is Garv call me Garv"))[0].text
    with sessions() as session:
        user = UserRepository(session).by_telegram_id(101)
        assert user.display_name is None and user.registration_step == "name"


def test_forwarded_text_cannot_become_personal_memory(sessions, settings):
    service = MessageService(sessions, settings)
    service.process(incoming(1, content="My name is Somebody", attachment_metadata={"forward_origin": {"type": "user"}}))
    with sessions.begin() as session:
        user = UserRepository(session).by_telegram_id(101)
        source = session.scalar(select(Message).where(Message.telegram_message_id == 1))
        fact = MemoryFact(subject="user", relation="name", object="Somebody", source_message_id=source.id, evidence=source.content)
        assert MemoryRepository(session).apply(user.id, [fact], {source.id}) == 0


def test_profile_edit_invalidates_inflight_answer(sessions, settings):
    complete_profile(MessageService(sessions, settings))
    started, release = Event(), Event()
    client = Mock()
    def parse(**kwargs):
        started.set()
        assert release.wait(5)
        return Mock(status="completed", output_parsed=GeneratedTurn(reply="Your old name is Garv", facts=[]))
    client.responses.parse.side_effect = parse
    service = MessageService(sessions, settings, OpenAIResponseService(settings, client))
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(service.process, incoming(5, content="Who am I?"))
        assert started.wait(5)
        try:
            service.process(incoming(6, content="Edit name"))
            service.process(incoming(7, content="New name"))
        finally:
            release.set()
        assert "profile changed" in future.result()[0].text
