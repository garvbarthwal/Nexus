from datetime import datetime
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator


class TaskProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_type: Literal["telegram_message"]
    message: str = Field(min_length=1, max_length=1200)
    context: str = Field(max_length=600)
    scheduled_for: AwareDatetime
    timezone_name: str = Field(min_length=1, max_length=100)
    source_message_id: UUID
    evidence: str = Field(min_length=1, max_length=600)

    @field_validator("message", "evidence")
    @classmethod
    def nonempty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Value cannot be blank")
        return value.strip()

    @field_validator("timezone_name")
    @classmethod
    def valid_zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("Use an IANA timezone") from None
        return value


TaskStatus = Literal["pending", "leased", "sending", "sent", "failed", "unknown", "cancelled"]


class TaskResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    user_id: UUID
    conversation_id: UUID
    task_type: str
    payload: dict[str, str]
    scheduled_for: datetime
    timezone_name: str
    next_attempt_at: datetime
    status: TaskStatus
    attempts: int
    last_error: str | None
    outgoing_message_id: UUID | None
    sent_at: datetime | None
    created_at: datetime


class WorkerResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str
    status: str
    started_at: datetime
    last_seen_at: datetime


class WorkerHealthResponse(BaseModel):
    healthy: bool
    active_workers: int
    workers: list[WorkerResponse]
