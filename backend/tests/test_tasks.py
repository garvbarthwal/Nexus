from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select
from telebot.apihelper import ApiTelegramException

from app.db.base import utcnow
from app.main import create_app
from app.models import Message, ScheduledTask, User
from app.repositories.task_repository import TaskRepository
from app.repositories.user_repository import UserRepository
from app.schemas.memory import GeneratedTurn
from app.schemas.task import TaskProposal
from app.services.message_service import MessageService
from app.services.openai_response_service import OpenAIResponseService
from app.services.response_service import ResponseService
from app.worker.service import TaskWorker, worker_health
from tests.test_integration import incoming

pytestmark = pytest.mark.integration


@pytest.fixture
def scheduled(sessions, settings):
    clock = SimpleNamespace(now=utcnow())
    responses = ResponseService()
    def generate(user, message, history, *, message_id, memories):
        return GeneratedTurn(reply="This uncommitted claim must not be shown.", facts=[], tasks=[TaskProposal(
            task_type="telegram_message", message="Submit the project report", context="Bring the final PDF.",
            scheduled_for=clock.now + timedelta(minutes=2), timezone_name="UTC", source_message_id=message_id,
            evidence=message.content,
        )])
    responses.generate_turn = Mock(side_effect=generate)
    service = MessageService(sessions, settings, responses)
    return service, responses, clock


def first_task(sessions):
    with sessions() as session:
        return session.scalar(select(ScheduledTask).order_by(ScheduledTask.created_at))


def test_ai_schedules_committed_task_with_context_and_deduplicates(scheduled, sessions):
    service, responses, clock = scheduled
    request = incoming(1, content="Remind me in two minutes to submit the report")
    reply = service.process(request)[0]
    assert "Reminder scheduled:" in reply.text and "uncommitted" not in reply.text
    task = first_task(sessions)
    assert str(task.id) in reply.text
    assert task.status == "pending" and task.scheduled_for == clock.now + timedelta(minutes=2)
    assert task.payload == {"message": "Submit the project report", "context": "Bring the final PDF."}
    assert service.process(request) == []
    responses.generate_turn.assert_called_once()


def test_waits_until_due_then_delivers_once_after_restart(scheduled, sessions, settings):
    service, _, clock = scheduled
    service.process(incoming(1, content="Remind me in two minutes"))
    bot = Mock()
    bot.send_message.return_value.message_id = 900
    worker = TaskWorker(sessions, settings, bot, clock=lambda: clock.now)
    assert worker.run_once() is False
    bot.send_message.assert_not_called()
    clock.now += timedelta(minutes=3)
    # A new process/object sees the persisted task without an in-memory scheduler.
    restarted = TaskWorker(sessions, settings, bot, clock=lambda: clock.now)
    assert restarted.run_once() is True
    assert restarted.run_once() is False
    bot.send_message.assert_called_once()
    assert bot.send_message.call_args.args[0] == 101
    assert "Bring the final PDF" in bot.send_message.call_args.args[1]
    task = first_task(sessions)
    assert task.status == "sent" and task.attempts == 1
    with sessions() as session:
        message = session.get(Message, task.outgoing_message_id)
        assert message.delivery_status == "sent" and message.telegram_message_id == 900


def test_multiple_workers_cannot_deliver_same_task(scheduled, sessions, settings):
    service, _, clock = scheduled
    service.process(incoming(1, content="Remind me later"))
    clock.now += timedelta(minutes=3)
    bot = Mock()
    bot.send_message.return_value.message_id = 900
    workers = [TaskWorker(sessions, settings, bot, clock=lambda: clock.now) for _ in range(4)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda worker: worker.run_once(), workers))
    bot.send_message.assert_called_once()


def test_expired_pre_send_claim_is_recovered_and_old_token_rejected(scheduled, sessions, settings):
    service, _, clock = scheduled
    service.process(incoming(1, content="Remind me later"))
    clock.now += timedelta(minutes=3)
    bot = Mock()
    bot.send_message.return_value.message_id = 900
    old = TaskWorker(sessions, settings, bot, clock=lambda: clock.now)
    claim = old.claim()
    clock.now += timedelta(seconds=settings.worker_lease_seconds + 1)
    new = TaskWorker(sessions, settings, bot, clock=lambda: clock.now)
    replacement = new.claim()
    assert replacement.task_id == claim.task_id and replacement.token != claim.token
    assert old.begin_delivery(claim) is None
    assert new.begin_delivery(replacement) is not None


def test_crash_after_sending_marker_is_not_blindly_retried(scheduled, sessions, settings):
    service, _, clock = scheduled
    service.process(incoming(1, content="Remind me later"))
    clock.now += timedelta(minutes=3)
    bot = Mock()
    worker = TaskWorker(sessions, settings, bot, clock=lambda: clock.now)
    claim = worker.claim()
    worker.begin_delivery(claim)
    clock.now += timedelta(seconds=settings.worker_lease_seconds + 1)
    assert TaskWorker(sessions, settings, bot, clock=lambda: clock.now).run_once() is False
    task = first_task(sessions)
    assert task.status == "unknown"
    with sessions() as session:
        assert session.get(Message, task.outgoing_message_id).delivery_status == "failed"
    bot.send_message.assert_not_called()


def test_rate_limit_is_persisted_and_retried_after_restart(scheduled, sessions, settings):
    service, _, clock = scheduled
    service.process(incoming(1, content="Remind me later"))
    clock.now += timedelta(minutes=3)
    bot = Mock()
    bot.send_message.side_effect = ApiTelegramException("sendMessage", Mock(), {
        "error_code": 429, "description": "Rate limited", "parameters": {"retry_after": 30}})
    worker = TaskWorker(sessions, settings, bot, clock=lambda: clock.now)
    worker.run_once()
    task = first_task(sessions)
    assert task.status == "pending" and task.next_attempt_at == clock.now + timedelta(seconds=30)
    outgoing_id = task.outgoing_message_id
    assert worker.run_once() is False
    clock.now += timedelta(seconds=31)
    bot.send_message.side_effect = None
    bot.send_message.return_value.message_id = 900
    TaskWorker(sessions, settings, bot, clock=lambda: clock.now).run_once()
    task = first_task(sessions)
    assert task.status == "sent" and task.attempts == 2 and task.outgoing_message_id == outgoing_id
    with sessions() as session:
        assert "delivery_error" not in session.get(Message, outgoing_id).message_metadata


@pytest.mark.parametrize("failure,expected", [
    (TimeoutError("uncertain"), "unknown"),
    (ApiTelegramException("sendMessage", Mock(), {"error_code": 500, "description": "Unknown"}), "unknown"),
    (ApiTelegramException("sendMessage", Mock(), {"error_code": 403, "description": "Blocked"}), "failed"),
])
def test_send_failures_are_tracked_without_resend(scheduled, sessions, settings, failure, expected):
    service, _, clock = scheduled
    service.process(incoming(1, content="Remind me later"))
    clock.now += timedelta(minutes=3)
    bot = Mock()
    bot.send_message.side_effect = failure
    worker = TaskWorker(sessions, settings, bot, clock=lambda: clock.now)
    worker.run_once()
    worker.run_once()
    assert first_task(sessions).status == expected
    bot.send_message.assert_called_once()


def test_cancellation_is_owner_scoped_and_invalidates_a_claim(scheduled, sessions, settings):
    service, _, clock = scheduled
    service.process(incoming(1, content="Remind me later"))
    task = first_task(sessions)
    outsider = service.process(incoming(1, 202, f"/cancel {task.id}"))[0]
    assert "not found" in outsider.text
    clock.now += timedelta(minutes=3)
    worker = TaskWorker(sessions, settings, Mock(), clock=lambda: clock.now)
    claim = worker.claim()
    owner = service.process(incoming(2, content=f"/cancel {task.id}"))[0]
    assert owner.text == "Reminder cancelled."
    assert worker.begin_delivery(claim) is None
    assert first_task(sessions).status == "cancelled"


def test_clear_deletes_tasks_only_for_owner(scheduled, sessions):
    service, _, _ = scheduled
    service.process(incoming(1, 101, "Remind me later"))
    service.process(incoming(1, 202, "Remind me later"))
    confirmation = service.process(incoming(2, 101, "/clear"))[0]
    service.confirm_clear(confirmation.id, 101, 101)
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(ScheduledTask)) == 1
        remaining = session.scalar(select(ScheduledTask))
        assert session.get(User, remaining.user_id).telegram_user_id == 202


@pytest.mark.parametrize("change,expected", [
    ({"scheduled_for": utcnow() - timedelta(minutes=1)}, "already passed"),
    ({"scheduled_for": utcnow() + timedelta(days=400)}, "next year"),
    ({"source_message_id": uuid4()}, "explicitly tell"),
    ({"evidence": "invented request"}, "explicitly tell"),
    ({"timezone_name": "Asia/Kolkata"}, "don't match"),
])
def test_invalid_scheduling_never_claims_success(scheduled, sessions, change, expected):
    service, responses, clock = scheduled
    original = responses.generate_turn.side_effect
    def generate(*args, **kwargs):
        turn = original(*args, **kwargs)
        turn.tasks[0] = turn.tasks[0].model_copy(update=change)
        return turn
    responses.generate_turn.side_effect = generate
    reply = service.process(incoming(1, content="Remind me later"))[0]
    assert expected in reply.text
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(ScheduledTask)) == 0


def test_timezone_persists_and_ai_gets_clock_context(sessions, settings):
    service = MessageService(sessions, settings)
    assert "Asia/Kolkata" in service.process(incoming(1, content="/timezone"))[0].text
    assert "Europe/London" in service.process(incoming(2, content="/timezone Europe/London"))[0].text
    assert "Europe/London" in MessageService(sessions, settings).process(incoming(3, content="/timezone"))[0].text
    assert "IANA" in service.process(incoming(4, content="/timezone nowhere/invalid"))[0].text
    client = Mock()
    client.responses.parse.return_value = Mock(status="completed", output_parsed=GeneratedTurn(reply="What time?", facts=[]))
    ai = OpenAIResponseService(settings, client)
    MessageService(sessions, settings, ai).process(incoming(5, content="Remind me tomorrow"))
    payload = json.loads(client.responses.parse.call_args.kwargs["input"][0]["content"])
    assert payload["scheduler_context"]["user_timezone"] == "Europe/London"
    assert payload["scheduler_context"]["now_utc"]


def test_no_transaction_during_delivery_and_health_is_protected(scheduled, sessions, settings):
    service, _, clock = scheduled
    service.process(incoming(1, content="Remind me later"))
    clock.now += timedelta(minutes=3)
    bot = Mock()
    def send(*args, **kwargs):
        assert sessions.kw["bind"].pool.checkedout() == 0
        return Mock(message_id=900)
    bot.send_message.side_effect = send
    worker = TaskWorker(sessions, settings, bot)
    # Use real clock for heartbeat freshness, then advance only the queued due time.
    with sessions.begin() as session:
        task = session.scalar(select(ScheduledTask))
        task.next_attempt_at = utcnow() - timedelta(seconds=1)
        user_id = task.user_id
    with TestClient(create_app(settings, sessions)) as client:
        headers = {"X-Admin-API-Key": "test-admin-key"}
        assert client.get("/api/v1/workers/health").status_code == 401
        assert client.get(f"/api/v1/users/{user_id}/tasks").status_code == 401
        assert client.get("/api/v1/workers/health", headers=headers).status_code == 503
        worker.run_once()
        assert client.get("/api/v1/workers/health", headers=headers).json()["healthy"] is True
        page = client.get(f"/api/v1/users/{user_id}/tasks", headers=headers).json()
        assert page["total"] == 1 and page["items"][0]["status"] == "sent"
        worker.heartbeat("stopped")
        assert worker_health(sessions, settings).healthy is False
