from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from unittest.mock import Mock
from uuid import uuid4
import json

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.main import create_app
from app.models import Conversation, MemoryEdge, MemoryNode, Message
from app.repositories.memory_repository import MemoryRepository
from app.repositories.user_repository import UserRepository
from app.schemas.memory import GeneratedTurn, MemoryFact
from app.services.message_service import MessageService
from app.services.openai_response_service import AIUnavailable, OpenAIResponseService
from app.services.response_service import ResponseService
from tests.test_integration import incoming

pytestmark = pytest.mark.integration


def remembering_service(sessions, settings):
    responses = ResponseService()
    def generate(user, message, history, *, message_id, memories):
        if (message.content or "").startswith("My name is "):
            name = message.content.removeprefix("My name is ")
            return GeneratedTurn(reply=f"Nice to meet you, {name}!", facts=[MemoryFact(
                subject="user", relation="name", object=name, source_message_id=message_id, evidence=message.content)])
        name = user.display_name or next((fact.object for fact in memories if fact.relation == "name"), None)
        return GeneratedTurn(reply=f"Your name is {name}." if name else "I don't know your name yet.", facts=[])
    responses.generate_turn = Mock(side_effect=generate)
    return MessageService(sessions, settings, responses), responses


def test_remembers_name_after_restart_and_beyond_history(sessions, settings):
    service, _ = remembering_service(sessions, settings.model_copy(update={"conversation_history_limit": 1}))
    service.process(incoming(1, content="My name is Garv"))
    for number in range(2, 5):
        service.process(incoming(number, content="hello"))
    restarted, responses = remembering_service(sessions, settings.model_copy(update={"conversation_history_limit": 1}))
    assert restarted.process(incoming(5, content="What is my name?"))[0].text == "Your name is Garv."
    responses.generate_turn.assert_not_called()
    assert restarted.process(incoming(6, content="Do you remember me?"))[0].text == "Your name is Garv."
    assert len(responses.generate_turn.call_args.args[2]) == 1
    assert "Garv" in restarted.process(incoming(7, content="/memories"))[0].text


def test_openai_uses_existing_history_and_then_persistent_graph(sessions, settings):
    # This starts with a message from the original placeholder-only version.
    MessageService(sessions, settings).process(incoming(1, content="My name is Garv"))
    payloads = []
    client = Mock()
    def parse(**kwargs):
        payload = json.loads(kwargs["input"][0]["content"])
        payloads.append(payload)
        source = next((row for row in payload["source_messages"] if row["text"] == "My name is Garv"), None)
        facts = [MemoryFact(subject="user", relation="name", object="Garv", source_message_id=source["id"],
                            evidence=source["text"])] if source else []
        assert source or payload["profile"].get("name") == "Garv" or any(row["object"] == "Garv" for row in payload["memories"])
        return Mock(status="completed", output_parsed=GeneratedTurn(reply="Your name is Garv.", facts=facts))
    client.responses.parse.side_effect = parse
    service = MessageService(sessions, settings, OpenAIResponseService(settings, client))
    assert service.process(incoming(2, content="What is my name?"))[0].text == "Your name is Garv."
    small_context = settings.model_copy(update={"conversation_history_limit": 1})
    restarted = MessageService(sessions, small_context, OpenAIResponseService(small_context, client))
    assert restarted.process(incoming(3, content="Do you remember me?"))[0].text == "Your name is Garv."
    assert payloads[-1]["profile"]["name"] == "Garv"
    assert not any(row["text"] == "My name is Garv" for row in payloads[-1]["history"])


def test_memory_isolation_and_graph_endpoint(sessions, settings):
    service, _ = remembering_service(sessions, settings)
    service.process(incoming(1, 101, "My name is Garv"))
    service.process(incoming(1, 202, "My name is Alice"))
    assert "Garv" in service.process(incoming(2, 101, "What is my name?"))[0].text
    assert "Alice" in service.process(incoming(2, 202, "What is my name?"))[0].text
    with sessions() as session:
        user = UserRepository(session).by_telegram_id(101)
        user_id = user.id
    path = f"/api/v1/users/{user_id}/memory-graph"
    with TestClient(create_app(settings, sessions)) as client:
        assert client.get(path).status_code == 401
        result = client.get(path, headers={"X-Admin-API-Key": "test-admin-key"}).json()
        assert result["total"] == 1
        assert result["edges"][0]["object"] == "Garv"
        assert "Alice" not in str(result)
        assert len(result["nodes"]) == 2


def test_name_correction_and_old_evidence_cannot_restore_it(sessions, settings):
    service, _ = remembering_service(sessions, settings)
    original = incoming(1, content="My name is Garv")
    service.process(original)
    service.process(incoming(2, content="My name is Gaurav"))
    with sessions.begin() as session:
        user = UserRepository(session).by_telegram_id(101)
        source = session.scalar(select(Message).where(Message.role == "user", Message.telegram_message_id == 1))
        fact = MemoryFact(subject="user", relation="name", object="Garv", source_message_id=source.id, evidence=source.content)
        assert MemoryRepository(session).apply(user.id, [fact], {source.id}) == 0
        graph = MemoryRepository(session).graph(user.id, 20, 0)
        assert graph.total == 1 and graph.edges[0].object == "Gaurav"
    assert "Gaurav" in service.process(incoming(3, content="What is my name?"))[0].text


def test_no_database_transaction_during_ai_and_provider_failure_retains_message(sessions, settings):
    service, responses = remembering_service(sessions, settings)
    def fail(user, message, history, **kwargs):
        assert sessions.kw["bind"].pool.checkedout() == 0
        with sessions() as session:
            assert session.get(Message, kwargs["message_id"]).content == "Hello"
        raise AIUnavailable("provider unavailable")
    responses.generate_turn.side_effect = fail
    reply = service.process(incoming(1, content="Hello"))[0]
    assert "couldn't get an AI reply" in reply.text
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(Message)) == 2
        assert session.scalar(select(func.count()).select_from(MemoryEdge)) == 0


def test_concurrent_duplicate_calls_ai_once(sessions, settings):
    service, responses = remembering_service(sessions, settings)
    request = incoming(1, content="My name is Garv")
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(service.process, [request] * 4))
    assert sum(map(len, results)) == 1
    assert responses.generate_turn.call_count == 1


def test_clear_removes_graph_and_cannot_be_undone_by_inflight_ai(sessions, settings):
    service, responses = remembering_service(sessions, settings)
    service.process(incoming(1, content="My name is Garv"))
    service.process(incoming(1, 202, "My name is Alice"))
    confirmation = service.process(incoming(2, content="/clear"))[0]
    started, release = Event(), Event()
    original = responses.generate_turn.side_effect
    def blocked(*args, **kwargs):
        started.set()
        assert release.wait(5)
        return original(*args, **kwargs)
    responses.generate_turn.side_effect = blocked
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(service.process, incoming(3, content="My name is Old"))
        try:
            assert started.wait(5)
            with pytest.raises(PermissionError):
                service.confirm_clear(confirmation.id, 202, 101)
            service.confirm_clear(confirmation.id, 101, 101)
        finally:
            release.set()
        assert future.result() == []
    with sessions() as session:
        first = UserRepository(session).by_telegram_id(101)
        second = UserRepository(session).by_telegram_id(202)
        assert MemoryRepository(session).count(first.id) == 0
        assert MemoryRepository(session).count(second.id) == 1
        assert session.scalar(select(func.count()).select_from(MemoryNode).where(MemoryNode.user_id == first.id)) == 0


def test_evidence_and_cross_user_sources_are_enforced(sessions, settings):
    service, _ = remembering_service(sessions, settings)
    service.process(incoming(1, 101, "My name is Garv"))
    service.process(incoming(1, 202, "My name is Alice"))
    with sessions.begin() as session:
        user = UserRepository(session).by_telegram_id(101)
        other = session.scalar(select(Message).where(Message.content == "My name is Alice"))
        fact = MemoryFact(subject="user", relation="name", object="Alice", source_message_id=other.id, evidence=other.content)
        repository = MemoryRepository(session)
        assert repository.apply(user.id, [fact], {other.id}) == 0
        source = session.scalar(select(Message).where(Message.content == "My name is Garv"))
        fact.source_message_id = source.id
        assert repository.apply(user.id, [fact], {source.id}) == 0
        assert repository.graph(user.id, 20, 0).edges[0].object == "Garv"


def test_composite_foreign_keys_prevent_cross_user_edges(sessions, settings):
    service, _ = remembering_service(sessions, settings)
    service.process(incoming(1, 101, "My name is Garv"))
    service.process(incoming(1, 202, "My name is Alice"))
    with sessions.begin() as session:
        first = UserRepository(session).by_telegram_id(101)
        second = UserRepository(session).by_telegram_id(202)
        edge = session.scalar(select(MemoryEdge).where(MemoryEdge.user_id == first.id))
        other_node = session.scalar(select(MemoryNode).where(MemoryNode.user_id == second.id))
        with pytest.raises(IntegrityError), session.begin_nested():
            edge.object_id = other_node.id
            session.flush()


def test_related_entity_retrieval_and_pagination(sessions, settings):
    service, _ = remembering_service(sessions, settings)
    service.process(incoming(1, content="I work on Nexus. Nexus is a personal assistant. Nexus uses PostgreSQL."))
    with sessions.begin() as session:
        user = UserRepository(session).by_telegram_id(101)
        source = session.scalar(select(Message).where(Message.role == "user"))
        facts = [MemoryFact(subject=subject, relation=relation, object=target, source_message_id=source.id, evidence=source.content)
                 for subject, relation, target in [("user", "works_on", "Nexus"), ("Nexus", "is_a", "personal assistant"),
                                                   ("Nexus", "works_on", "PostgreSQL")]]
        repository = MemoryRepository(session)
        assert repository.apply(user.id, facts, {source.id}) == 3
        context = repository.context(user.id, "PostgreSQL", 3)
        assert any(row.object == "personal assistant" for row in context)
        page = repository.graph(user.id, 1, 1)
        assert page.total == 3 and len(page.edges) == 1
