from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator
from app.schemas.task import TaskProposal

Relation = Literal["name", "lives_in", "studies_at", "works_at", "works_on", "likes", "dislikes", "knows", "has_goal", "is_a", "prefers"]


class MemoryFact(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: str = Field(min_length=1, max_length=160)
    relation: Relation
    object: str = Field(min_length=1, max_length=160)
    source_message_id: UUID
    evidence: str = Field(min_length=1, max_length=600)

    @field_validator("subject", "object", "evidence")
    @classmethod
    def nonempty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Value cannot be blank")
        return value.strip()


class GeneratedTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reply: str = Field(min_length=1, max_length=12000)
    facts: list[MemoryFact] = Field(max_length=8)
    tasks: list[TaskProposal] = Field(default_factory=list, max_length=3)

    @field_validator("reply")
    @classmethod
    def nonempty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Reply cannot be blank")
        return value.strip()


class MemoryEdgeResponse(BaseModel):
    id: UUID
    subject_id: UUID
    subject: str
    relation: str
    object_id: UUID
    object: str
    source_message_id: UUID
    evidence: str
    updated_at: datetime


class MemoryNodeResponse(BaseModel):
    id: UUID
    label: str


class MemoryGraphResponse(BaseModel):
    nodes: list[MemoryNodeResponse]
    edges: list[MemoryEdgeResponse]
    total: int
    limit: int
    offset: int
