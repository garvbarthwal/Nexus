from datetime import datetime, timedelta, timezone
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Message, ScheduledTask
from app.repositories.task_repository import TaskRepository
from app.schemas.task import TaskProposal


class TaskValidationError(ValueError):
    pass


class TaskService:
    def __init__(self, session: Session, settings: Settings):
        self.repository = TaskRepository(session)
        self.settings = settings

    def schedule(self, user_id: UUID, conversation_id: UUID, source: Message,
                 proposals: list[TaskProposal], now: datetime) -> list[ScheduledTask]:
        if not proposals:
            return []
        body = source.content or source.caption or ""
        if source.role != "user" or source.conversation_id != conversation_id:
            raise TaskValidationError("I couldn't verify the scheduling request. Please send it again.")
        if any(key.startswith("forward_") for key in source.message_metadata):
            raise TaskValidationError("Please send your reminder request directly rather than forwarding it.")
        if self.repository.active_count(user_id) + len(proposals) > self.settings.max_pending_tasks_per_user:
            raise TaskValidationError("You have too many pending reminders. Cancel an existing one with /cancel first.")
        # Validate every proposal before inserting any, so multi-reminder requests are atomic.
        for proposal in proposals:
            self._validate(proposal, source.id, body, now)
        return [self.repository.add(
            user_id=user_id, conversation_id=conversation_id, source_message_id=source.id, request_index=index,
            task_type=proposal.task_type, payload={"message": proposal.message, "context": proposal.context},
            scheduled_for=proposal.scheduled_for.astimezone(timezone.utc), timezone_name=proposal.timezone_name,
            next_attempt_at=proposal.scheduled_for.astimezone(timezone.utc),
        ) for index, proposal in enumerate(proposals)]

    @staticmethod
    def _validate(proposal: TaskProposal, source_id: UUID, body: str, now: datetime) -> None:
        if proposal.source_message_id != source_id or proposal.evidence not in body:
            raise TaskValidationError("Please explicitly tell me what to remind you about and when.")
        when = proposal.scheduled_for
        if when <= now:
            raise TaskValidationError("That reminder time has already passed. Please choose a future date and time.")
        if when > now + timedelta(days=366):
            raise TaskValidationError("Please choose a reminder time within the next year.")
        local = when.astimezone(ZoneInfo(proposal.timezone_name))
        if when.utcoffset() != local.utcoffset():
            raise TaskValidationError("The time and timezone don't match. Please give an exact date, time, and timezone.")

    @staticmethod
    def confirmation(tasks: list[ScheduledTask]) -> str:
        lines = ["Reminder scheduled:" if len(tasks) == 1 else "Reminders scheduled:"]
        for task in tasks:
            local = task.scheduled_for.astimezone(ZoneInfo(task.timezone_name))
            lines.append(f"{local:%Y-%m-%d %H:%M:%S} ({task.timezone_name})\n{task.payload['message']}")
            if task.payload.get("context"):
                lines.append(task.payload["context"])
            lines.append(f"Cancel: /cancel {task.id}")
        return "\n\n".join(lines)

    def cancel(self, task_id: UUID, user_id: UUID, conversation_id: UUID) -> str:
        task = self.repository.get(task_id, lock=True)
        if task is None or task.user_id != user_id or task.conversation_id != conversation_id:
            return "Reminder not found in your conversation. Use /reminders to see yours."
        if task.status == "sending":
            return "This reminder is already being sent and can no longer be cancelled."
        if task.status == "unknown":
            return "Delivery of this reminder is uncertain; it may already have arrived. It will not be resent automatically."
        if task.status == "sent":
            return "This reminder has already been delivered."
        task.status = "cancelled"
        task.lease_token = None
        task.lease_expires_at = None
        return "Reminder cancelled."

    def list_for_user(self, user_id: UUID) -> str:
        tasks, total = self.repository.page(user_id, 20, 0, unresolved_only=True)
        if not tasks:
            return "You have no pending reminders. Tell me what to remind you about and when."
        lines = [f"Your reminders ({len(tasks)} of {total}):"]
        for task in tasks:
            local = task.scheduled_for.astimezone(ZoneInfo(task.timezone_name))
            lines.append(f"{local:%Y-%m-%d %H:%M:%S} ({task.timezone_name}) — {task.status}\n"
                         f"{task.payload['message'][:200]}\n/cancel {task.id}")
        return "\n\n".join(lines)
