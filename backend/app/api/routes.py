from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.api.dependencies import Limit, Offset, SessionDependency, require_admin
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.user_repository import UserRepository
from app.repositories.memory_repository import MemoryRepository
from app.schemas.memory import MemoryGraphResponse
from app.schemas.message import ConversationStats, MessageResponse, Page
from app.schemas.user import ConversationResponse, UserResponse
from app.repositories.task_repository import TaskRepository, WorkerRepository
from app.schemas.task import TaskResponse, WorkerHealthResponse, WorkerResponse
from app.db.base import utcnow

router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_admin)])


@router.get("/users/{user_id}/tasks", response_model=Page[TaskResponse])
def scheduled_tasks(user_id: UUID, session: SessionDependency, limit: Limit = 20, offset: Offset = 0):
    if UserRepository(session).get(user_id) is None:
        raise HTTPException(404, "User not found")
    items, total = TaskRepository(session).page(user_id, limit, offset)
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/workers/health", response_model=WorkerHealthResponse, responses={503: {"model": WorkerHealthResponse}})
def workers_health(request: Request, response: Response, session: SessionDependency):
    repository = WorkerRepository(session)
    active = repository.active_count(utcnow(), request.app.state.settings.worker_health_max_age_seconds)
    response.status_code = 200 if active else 503
    return WorkerHealthResponse(healthy=active > 0, active_workers=active,
                               workers=[WorkerResponse.model_validate(row) for row in repository.recent()])


@router.get("/users/{user_id}/memory-graph", response_model=MemoryGraphResponse)
def memory_graph(user_id: UUID, session: SessionDependency, limit: Limit = 50, offset: Offset = 0):
    if UserRepository(session).get(user_id) is None:
        raise HTTPException(404, "User not found")
    return MemoryRepository(session).graph(user_id, limit, offset)


@router.get("/users", response_model=Page[UserResponse])
def list_users(session: SessionDependency, limit: Limit = 20, offset: Offset = 0):
    items, total = UserRepository(session).page(limit, offset)
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/users/{user_id}", response_model=UserResponse)
def get_user(user_id: UUID, session: SessionDependency):
    user = UserRepository(session).get(user_id)
    if user is None:
        raise HTTPException(404, "User not found")
    return user


@router.get("/users/{user_id}/conversations", response_model=Page[ConversationResponse])
def list_conversations(user_id: UUID, session: SessionDependency, limit: Limit = 20, offset: Offset = 0):
    if UserRepository(session).get(user_id) is None:
        raise HTTPException(404, "User not found")
    items, total = ConversationRepository(session).page_for_user(user_id, limit, offset)
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/conversations/{conversation_id}/messages", response_model=Page[MessageResponse])
def list_messages(conversation_id: UUID, session: SessionDependency, limit: Limit = 20, offset: Offset = 0):
    if ConversationRepository(session).get(conversation_id) is None:
        raise HTTPException(404, "Conversation not found")
    items, total = MessageRepository(session).page(conversation_id, limit, offset)
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/conversations/{conversation_id}/stats", response_model=ConversationStats)
def conversation_stats(conversation_id: UUID, session: SessionDependency):
    conversation = ConversationRepository(session).get(conversation_id)
    if conversation is None:
        raise HTTPException(404, "Conversation not found")
    user = UserRepository(session).get(conversation.user_id)
    return {**MessageRepository(session).counts(conversation_id), "account_created_at": user.created_at}
