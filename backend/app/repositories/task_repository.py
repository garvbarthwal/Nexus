from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import ScheduledTask, WorkerHeartbeat
from app.repositories.message_repository import MessageRepository

ACTIVE_STATUSES = ("pending", "leased", "sending")


class TaskRepository:
    def __init__(self, session: Session):
        self.session = session

    def check_schema(self) -> None:
        self.session.execute(select(ScheduledTask).limit(0))
        self.session.execute(select(WorkerHeartbeat).limit(0))

    def get(self, task_id: UUID, *, lock: bool = False) -> ScheduledTask | None:
        statement = select(ScheduledTask).where(ScheduledTask.id == task_id)
        if lock:
            statement = statement.with_for_update()
        return self.session.scalar(statement.execution_options(populate_existing=True))

    def add(self, **values) -> ScheduledTask:
        task = ScheduledTask(**values)
        self.session.add(task)
        self.session.flush()
        return task

    def active_count(self, user_id: UUID) -> int:
        return self.session.scalar(select(func.count()).select_from(ScheduledTask).where(
            ScheduledTask.user_id == user_id, ScheduledTask.status.in_(ACTIVE_STATUSES))) or 0

    def page(self, user_id: UUID, limit: int, offset: int, *, unresolved_only: bool = False) -> tuple[list[ScheduledTask], int]:
        filters = [ScheduledTask.user_id == user_id]
        if unresolved_only:
            filters.append(ScheduledTask.status.not_in(("sent", "cancelled")))
        rows = self.session.scalars(select(ScheduledTask).where(*filters)
            .order_by(ScheduledTask.scheduled_for, ScheduledTask.id).limit(limit).offset(offset)).all()
        count = self.session.scalar(select(func.count()).select_from(ScheduledTask).where(*filters)) or 0
        return list(rows), count

    def claim(self, now: datetime, lease_seconds: int) -> ScheduledTask | None:
        task = self.session.scalar(select(ScheduledTask).where(
            ScheduledTask.status == "pending", ScheduledTask.next_attempt_at <= now,
        ).order_by(ScheduledTask.next_attempt_at, ScheduledTask.id).limit(1).with_for_update(skip_locked=True))
        if task is None:
            return None
        task.status = "leased"
        task.lease_token = uuid4()
        task.lease_expires_at = now + timedelta(seconds=lease_seconds)
        return task

    def recover_expired(self, now: datetime, limit: int = 100) -> int:
        tasks = self.session.scalars(select(ScheduledTask).where(
            ScheduledTask.status.in_(("leased", "sending")), ScheduledTask.lease_expires_at <= now,
        ).order_by(ScheduledTask.lease_expires_at).limit(limit).with_for_update(skip_locked=True)).all()
        for task in tasks:
            if task.status == "leased":
                # No network send has started, so retrying this abandoned claim is safe.
                task.status = "pending"
                task.lease_token = None
                task.lease_expires_at = None
            else:
                # Telegram has no send-message idempotency key. Never resend this automatically.
                task.status = "unknown"
                task.last_error = "worker_interrupted_during_send"
                if task.outgoing_message_id:
                    MessageRepository(self.session).update_delivery(task.outgoing_message_id, "failed", error=task.last_error)
        return len(tasks)

    def delete_for_conversation(self, conversation_id: UUID) -> None:
        self.session.execute(delete(ScheduledTask).where(ScheduledTask.conversation_id == conversation_id))


class WorkerRepository:
    def __init__(self, session: Session):
        self.session = session

    def heartbeat(self, worker_id: UUID, name: str, now: datetime, status: str = "running") -> None:
        statement = insert(WorkerHeartbeat).values(id=worker_id, name=name, last_seen_at=now, status=status)
        self.session.execute(statement.on_conflict_do_update(index_elements=[WorkerHeartbeat.id],
                             set_={"last_seen_at": now, "status": status, "name": name}))
        self.session.execute(delete(WorkerHeartbeat).where(WorkerHeartbeat.last_seen_at < now - timedelta(days=7)))

    def recent(self, limit: int = 100) -> list[WorkerHeartbeat]:
        return list(self.session.scalars(select(WorkerHeartbeat).order_by(WorkerHeartbeat.last_seen_at.desc()).limit(limit)).all())

    def active_count(self, now: datetime, max_age_seconds: int, name: str | None = None) -> int:
        statement = select(func.count()).select_from(WorkerHeartbeat).where(
            WorkerHeartbeat.status == "running", WorkerHeartbeat.last_seen_at >= now - timedelta(seconds=max_age_seconds))
        if name:
            statement = statement.where(WorkerHeartbeat.name == name)
        return self.session.scalar(statement) or 0
