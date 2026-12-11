from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from uuid import UUID, uuid4

from sqlalchemy.orm import Session, sessionmaker
from telebot.apihelper import ApiTelegramException

from app.config import Settings
from app.db.base import utcnow
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.task_repository import TaskRepository, WorkerRepository
from app.schemas.task import WorkerHealthResponse, WorkerResponse

logger = logging.getLogger("nexus.worker.tasks")


@dataclass(frozen=True)
class Claim:
    task_id: UUID
    conversation_id: UUID
    token: UUID


@dataclass(frozen=True)
class Delivery:
    chat_id: int
    message_id: UUID
    text: str


class TaskWorker:
    def __init__(self, sessions: sessionmaker[Session], settings: Settings, bot,
                 clock: Callable[[], datetime] = utcnow):
        self.sessions = sessions
        self.settings = settings
        self.bot = bot
        self.clock = clock
        self.worker_id = uuid4()

    def heartbeat(self, status: str = "running") -> None:
        with self.sessions.begin() as session:
            WorkerRepository(session).heartbeat(self.worker_id, self.settings.worker_name, self.clock(), status)

    def claim(self) -> Claim | None:
        with self.sessions.begin() as session:
            repository = TaskRepository(session)
            repository.recover_expired(self.clock())
            task = repository.claim(self.clock(), self.settings.worker_lease_seconds)
            if task is None:
                return None
            return Claim(task.id, task.conversation_id, task.lease_token)

    def begin_delivery(self, claim: Claim) -> Delivery | None:
        with self.sessions.begin() as session:
            conversation = ConversationRepository(session).get(claim.conversation_id, lock=True)
            task = TaskRepository(session).get(claim.task_id, lock=True)
            now = self.clock()
            if (conversation is None or task is None or task.status != "leased" or task.lease_token != claim.token
                    or task.lease_expires_at is None or task.lease_expires_at <= now):
                return None
            if task.task_type != "telegram_message" or task.attempts >= self.settings.worker_max_attempts:
                task.status = "failed"
                task.last_error = "task_not_executable"
                return None
            body = f"⏰ Reminder\n\n{task.payload['message']}"
            if task.payload.get("context"):
                body += "\n\n" + task.payload["context"]
            messages = MessageRepository(session)
            outgoing = messages.get(task.outgoing_message_id) if task.outgoing_message_id else None
            if outgoing is None:
                outgoing = messages.save_outgoing(task.conversation_id, body, {"kind": "scheduled_notification", "task_id": str(task.id)})
                task.outgoing_message_id = outgoing.id
            else:
                outgoing.delivery_status = "pending"
            task.status = "sending"
            task.attempts += 1
            task.lease_expires_at = now + timedelta(seconds=self.settings.worker_lease_seconds)
            return Delivery(conversation.telegram_chat_id, outgoing.id, body)

    def run_once(self) -> bool:
        self.heartbeat()
        claim = self.claim()
        if claim is None:
            return False
        delivery = self.begin_delivery(claim)
        if delivery is None:
            return True
        # The sending marker commits before HTTP. No transaction spans the network call.
        try:
            result = self.bot.send_message(delivery.chat_id, delivery.text, timeout=20)
        except ApiTelegramException as error:
            retry_after = error.result_json.get("parameters", {}).get("retry_after")
            if error.error_code == 429 and isinstance(retry_after, (int, float)) and 0 <= retry_after <= 86400:
                self.finish(claim, "retry", error="telegram_rate_limited", retry_after=float(retry_after))
            elif error.error_code < 500:
                self.finish(claim, "failed", error=f"telegram_rejected_{error.error_code}")
            else:
                self.finish(claim, "unknown", error="telegram_delivery_unknown")
        except Exception:
            self.finish(claim, "unknown", error="telegram_delivery_unknown")
        else:
            self.finish(claim, "sent", telegram_message_id=result.message_id)
        self.heartbeat()
        return True

    def finish(self, claim: Claim, outcome: str, *, telegram_message_id: int | None = None,
               error: str | None = None, retry_after: float = 0) -> None:
        with self.sessions.begin() as session:
            ConversationRepository(session).get(claim.conversation_id, lock=True)
            task = TaskRepository(session).get(claim.task_id, lock=True)
            if task is None or task.lease_token != claim.token or task.status not in {"sending", "unknown"}:
                return
            now = self.clock()
            task.last_error = error
            if outcome == "sent":
                task.status = "sent"
                task.sent_at = now
                status = "sent"
            elif outcome == "retry" and task.attempts < self.settings.worker_max_attempts:
                task.status = "pending"
                task.next_attempt_at = now + timedelta(seconds=max(1, retry_after))
                status = "failed"
            else:
                task.status = "failed" if outcome == "retry" else outcome
                status = "failed"
            task.lease_expires_at = None
            task.lease_token = None
            if task.outgoing_message_id:
                MessageRepository(session).update_delivery(task.outgoing_message_id, status, telegram_message_id, error)
            logger.info("scheduled_task_updated", extra={"fields": {"task_id": str(task.id), "status": task.status}})


def worker_health(sessions: sessionmaker[Session], settings: Settings, name: str | None = None) -> WorkerHealthResponse:
    with sessions() as session:
        repository = WorkerRepository(session)
        active = repository.active_count(utcnow(), settings.worker_health_max_age_seconds, name)
        return WorkerHealthResponse(healthy=active > 0, active_workers=active,
                                    workers=[WorkerResponse.model_validate(row) for row in repository.recent()])
