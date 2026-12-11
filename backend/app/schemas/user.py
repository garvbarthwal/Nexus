from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    telegram_user_id: int
    username: str | None
    first_name: str | None
    last_name: str | None
    language_code: str | None
    timezone_name: str | None = None
    display_name: str | None = None
    profile_name_updated_at: datetime | None = None
    profile_name_message_id: int | None = None
    address: str | None = None
    gender: str | None = None
    registration_step: str | None = None
    registration_completed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    last_active_at: datetime


class ConversationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    user_id: UUID
    telegram_chat_id: int
    created_at: datetime
    updated_at: datetime
