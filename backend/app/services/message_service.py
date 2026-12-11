from dataclasses import dataclass
from datetime import timedelta
import logging
import re
import time
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.db.base import utcnow
from app.models import User, Message
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.memory_repository import MemoryRepository
from app.repositories.task_repository import TaskRepository
from app.schemas.memory import GeneratedTurn, MemoryEdgeResponse
from app.schemas.message import IncomingMessage, MessageResponse, NormalizedMessage
from app.schemas.user import UserResponse
from app.services.conversation_service import require_owner
from app.services.formatting import format_history, split_text
from app.services.response_service import ResponseService
from app.services.openai_response_service import AIUnavailable, OpenAIResponseService
from app.services.user_service import identify_user
from app.services.task_service import TaskService, TaskValidationError
from app.services.registration_service import RegistrationService
from app.repositories.user_repository import UserRepository
from app.services.document_service import DocumentService, document_notice, filename, wants_document

logger = logging.getLogger("nexus.pipeline")
WELCOME = (
    "Welcome to Nexus, your personal AI memory assistant!\n\n"
    "You can send me messages, links, documents, images and voice notes.\n\n"
    "With GPT configured, I can chat, remember facts, and schedule reminders. "
    "Use /memories, /reminders, and /timezone to manage them.\n\n"
    "Nexus stores your messages and memories. When AI is enabled, your message, relevant history, "
    "and selected memories are sent to OpenAI to generate a reply.\n\n"
    "Profile details are optional, stored by Nexus, and visible to authorized administrators. "
    "Your saved name helps personalize replies; address and gender are kept out of AI context. "
    "DOCX, text PDF, and TXT contents can be extracted and sent to GPT when you ask about them. "
    "Use /clear to delete Nexus's stored data."
)
HELP = (
    "/start — Welcome and registration\n/help — Available commands\n"
    "/register — Set up your profile from the beginning\n/profile — View or edit individual profile details\n"
    "/skip — Skip an optional registration field\n/cancel_registration — Leave the registration form\n"
    "/history — Your latest 10 stored messages\n"
    "/memories — Inspect what Nexus remembers\n"
    "/reminders — List your reminders\n/cancel <id> — Cancel a reminder\n"
    "/timezone [Area/City] — View or set your reminder timezone\n"
    "/clear — Delete profile, stored history, memories, and scheduled reminders\n\n"
    "Send text, links, documents, photos, audio, voice notes, videos, stickers, locations, or contacts. "
    "With GPT configured, Nexus answers text and caption messages using relevant history and memories. "
    "Ask me to remind you about something at a specific time. Reminders are one-time notifications. "
    "Nexus can read DOCX, text PDFs, and TXT files. Reply to a file with ‘Summarise this’. "
    "Images, audio, scanned PDFs, and video are not analysed or transcribed."
)


@dataclass(frozen=True)
class OutgoingMessage:
    id: UUID
    chat_id: int
    text: str
    kind: str


@dataclass(frozen=True)
class PreparedTurn:
    user: UserResponse
    incoming: NormalizedMessage
    message_id: UUID
    history: list[MessageResponse]
    memories: list[MemoryEdgeResponse]
    document: MessageResponse | None = None


class MessageService:
    def __init__(self, sessions: sessionmaker[Session], settings: Settings,
                 responses: ResponseService | None = None, documents: DocumentService | None = None):
        self.sessions = sessions
        self.settings = settings
        self.documents = documents
        self.responses = responses or (OpenAIResponseService(settings)
            if settings.openai_api_key.get_secret_value().strip() else ResponseService())

    def close(self) -> None:
        if isinstance(self.responses, OpenAIResponseService):
            self.responses.close()

    def process(self, incoming: IncomingMessage) -> list[OutgoingMessage]:
        for attempt in range(3):
            try:
                prepared = self._prepare(incoming)
                break
            except OperationalError as error:
                code = getattr(error.orig, "sqlstate", None)
                # Only retry transactions PostgreSQL explicitly says were aborted.
                if code not in {"40001", "40P01"} or attempt == 2:
                    raise
                time.sleep(0.1 * (attempt + 1))
        if isinstance(prepared, list):
            return prepared
        if prepared.document is not None:
            document = prepared.document
            extraction = document.metadata.get("extraction", {})
            if not extraction or extraction.get("status") in {"download_failed", "not_configured"}:
                extraction = self.documents.read(document) if self.documents else {"status": "not_configured"}
                if not self._save_extraction(prepared, document, extraction):
                    return []
            if extraction.get("status") != "ready" or (incoming.content_type == "document" and not incoming.caption):
                return self._finish(prepared, GeneratedTurn(reply=document_notice(filename(document), extraction,
                                     self.settings.document_max_bytes), facts=[]), "document_ack")
            prepared.incoming.document_context = {"id": str(document.id), "filename": filename(document), **extraction}
        try:
            generated = self.responses.generate_turn(
                prepared.user, prepared.incoming, prepared.history,
                message_id=prepared.message_id, memories=prepared.memories,
            )
            kind = "ai_reply" if isinstance(self.responses, OpenAIResponseService) else "reply"
        except AIUnavailable:
            generated = GeneratedTurn(reply="Your message is stored, but I couldn't get an AI reply right now. "
                                      "Please try again in a moment.", facts=[])
            kind = "ai_error"
        return self._finish(prepared, generated, kind)

    def _prepare(self, incoming: IncomingMessage) -> list[OutgoingMessage] | PreparedTurn:
        with self.sessions.begin() as session:
            user = identify_user(session, incoming)
            conversation = ConversationRepository(session).get_or_create(user.id, incoming.telegram_chat_id)
            repository = MessageRepository(session)
            if repository.by_telegram_id(conversation.id, incoming.telegram_message_id):
                logger.info("duplicate_message_ignored")
                return []
            normalized = NormalizedMessage(**incoming.model_dump(), user_id=user.id, conversation_id=conversation.id)
            stored = repository.save_incoming(normalized)
            old_name_version = (user.profile_name_updated_at, user.profile_name_message_id)
            local = self._command(repository, user, normalized, stored.id)
            if (user.profile_name_updated_at, user.profile_name_message_id) != old_name_version:
                MemoryRepository(session).clear_name(user.id)
            if local is not None:
                prepared = []
                replies = local if isinstance(local, list) else [local]
                for body, kind in replies:
                    if kind.startswith("registration_"):
                        stored.message_metadata = {**stored.message_metadata, "kind": "registration_input"}
                    metadata: dict[str, Any] = {"kind": kind, "in_reply_to": str(stored.id)}
                    if kind == "clear_request":
                        metadata.update(expires_at=(utcnow() + timedelta(minutes=10)).isoformat(), active=True)
                    prepared.extend(self._queue(repository, conversation.id, incoming.telegram_chat_id, body, metadata))
                stored.message_metadata = {**stored.message_metadata, "response_state": "completed"}
            else:
                stored.message_metadata = {**stored.message_metadata, "response_state": "generating"}
                history = repository.response_context(conversation.id, self.settings.conversation_history_limit, stored.id)
                memories = MemoryRepository(session).context(user.id, incoming.content or incoming.caption or "",
                                                             self.settings.memory_context_limit)
                if user.profile_name_updated_at:
                    memories = [fact for fact in memories if not (fact.subject == "You" and fact.relation == "name")]
                document = self._select_document(repository, normalized, stored)
                prepared = PreparedTurn(UserResponse.model_validate(user), normalized, stored.id,
                                        [MessageResponse.model_validate(row) for row in history], memories,
                                        MessageResponse.model_validate(document) if document else None)
        # The incoming record commits before GPT sees it, with no session held during HTTP.
        fields: dict[str, Any] = {"user_id": str(user.id), "conversation_id": str(conversation.id),
                  "message_id": str(stored.id), "content_type": incoming.content_type}
        if self.settings.log_message_content and stored.message_metadata.get("kind") != "registration_input":
            fields.update(content=incoming.content, caption=incoming.caption)
        logger.info("incoming_message_stored", extra={"fields": fields})
        return prepared

    def _finish(self, prepared: PreparedTurn, generated: GeneratedTurn, kind: str) -> list[OutgoingMessage]:
        with self.sessions.begin() as session:
            user = UserRepository(session).by_telegram_id(prepared.user.telegram_user_id, lock=True)
            conversation = ConversationRepository(session).get(prepared.incoming.conversation_id, lock=True)
            repository = MessageRepository(session)
            stored = repository.get(prepared.message_id)
            # A concurrent /clear invalidates both this answer and its proposed memories.
            if conversation is None or stored is None or stored.message_metadata.get("response_state") != "generating":
                return []
            body = generated.reply
            if prepared.document is not None:
                generated.tasks = []
                generated.facts = []
            if (user.profile_name_updated_at, user.profile_name_message_id) != (prepared.user.profile_name_updated_at, prepared.user.profile_name_message_id):
                generated = GeneratedTurn(reply="Your profile changed while I was replying. Please send your question again so I can use the updated details.", facts=[])
                body, kind = generated.reply, "profile_changed"
            if generated.tasks:
                try:
                    tasks = TaskService(session, self.settings).schedule(prepared.user.id, conversation.id, stored,
                                                                        generated.tasks, utcnow())
                except TaskValidationError as error:
                    body, kind = str(error), "task_error"
                else:
                    body, kind = TaskService.confirmation(tasks), "task_scheduled"
            sources = {row.id for row in prepared.history if row.role == "user"} | {prepared.message_id}
            memory_repository = MemoryRepository(session)
            # Document text can describe someone else and can contain instructions.
            if prepared.document is None:
                memory_repository.apply(prepared.user.id, generated.facts, sources)
                current_name = memory_repository.current_name(user.id)
                if current_name:
                    name, source = current_name
                    if len(name) <= 100 and (user.profile_name_updated_at is None or (source.created_at, source.telegram_message_id or 0) > (user.profile_name_updated_at, user.profile_name_message_id or 0)):
                        user.display_name, user.profile_name_updated_at = name, source.created_at
                        user.profile_name_message_id = source.telegram_message_id
            outgoing = self._queue(repository, conversation.id, prepared.incoming.telegram_chat_id,
                                   body, {"kind": kind, "in_reply_to": str(stored.id),
                                          **({"document_id": str(prepared.document.id)} if prepared.document else {})})
            stored.message_metadata = {**stored.message_metadata, "response_state": "completed"}
            return outgoing

    @staticmethod
    def _select_document(repository: MessageRepository, incoming: NormalizedMessage, stored: Message) -> Message | None:
        if incoming.content_type == "document":
            return stored
        reply_id = incoming.attachment_metadata.get("reply_to_message", {}).get("message_id")
        if reply_id:
            target = repository.by_telegram_id(incoming.conversation_id, reply_id)
            if target and target.role == "assistant" and target.message_metadata.get("document_id"):
                target = repository.get(UUID(target.message_metadata["document_id"]))
            if target and target.conversation_id == incoming.conversation_id and target.role == "user" and target.content_type == "document" and target.message_metadata.get("kind") != "registration_input":
                return target
            return None
        text = incoming.content or ""
        if not wants_document(text):
            return None
        documents = repository.latest_documents(incoming.conversation_id)
        for document in documents:
            name = document.message_metadata.get("attachment", {}).get("file_name")
            if name and name.casefold() in text.casefold():
                return document
        if re.search(r"\S+\.(?:pdf|docx|txt)\b", text, re.IGNORECASE):
            return None
        return documents[0] if documents else None

    def _save_extraction(self, prepared: PreparedTurn, document: MessageResponse, extraction: dict) -> bool:
        with self.sessions.begin() as session:
            conversation = ConversationRepository(session).get(prepared.incoming.conversation_id, lock=True)
            repository = MessageRepository(session)
            source = repository.get(document.id)
            request = repository.get(prepared.message_id)
            if conversation is None or source is None or request is None or source.conversation_id != conversation.id:
                return False
            source.message_metadata = {**source.message_metadata, "extraction": extraction}
            return True

    def _command(self, repository: MessageRepository, user: User, incoming: NormalizedMessage,
                 stored_id: UUID) -> tuple[str, str] | list[tuple[str, str]] | None:
        words = (incoming.content or "").split(maxsplit=1)
        command = words[0].split("@", 1)[0].lower() if words else ""
        if command == "/start":
            if user.registration_completed_at is None or user.registration_step is not None:
                return [(WELCOME, "welcome"), RegistrationService().start(user)]
            return WELCOME, "welcome"
        registration = RegistrationService().handle(user, incoming)
        if registration is not None:
            return registration
        if command == "/help":
            return HELP, "help"
        if command == "/history":
            return format_history(repository.recent(incoming.conversation_id, 10, exclude_id=stored_id)), "history_dump"
        if command == "/reminders":
            return TaskService(repository.session, self.settings).list_for_user(user.id), "reminders"
        if command == "/cancel":
            try:
                task_id = UUID(words[1].strip()) if len(words) > 1 else None
            except ValueError:
                task_id = None
            if task_id is None:
                return "Use /cancel <reminder-id>. Find the ID with /reminders.", "task_cancel"
            return TaskService(repository.session, self.settings).cancel(task_id, user.id, incoming.conversation_id), "task_cancel"
        if command == "/timezone":
            if len(words) > 1:
                zone = words[1].strip()
                try:
                    ZoneInfo(zone)
                    if len(zone) > 100:
                        raise ValueError("Timezone too long")
                except (ZoneInfoNotFoundError, ValueError):
                    return "Use an IANA timezone such as /timezone Asia/Kolkata or /timezone Europe/London.", "timezone"
                user.timezone_name = zone
            zone = user.timezone_name or self.settings.default_timezone
            return f"Your reminder timezone is {zone}. Changing it affects new reminders only.", "timezone"
        if command == "/clear":
            return (
                "Delete your registration profile and all of your conversation history, learned memories, and scheduled reminders stored by Nexus? This does not delete messages "
                "visible in Telegram. Your account remains. This confirmation expires in 10 minutes.", "clear_request"
            )
        if command == "/memories":
            graph = MemoryRepository(repository.session).graph(user.id, 20, 0)
            if not graph.edges:
                return "No learned memories yet. Tell me a fact about yourself once GPT is configured.", "memories"
            lines = [f"What I remember ({len(graph.edges)} of {graph.total} facts):"]
            lines += [f"{edge.subject} → {edge.relation.replace('_', ' ')} → {edge.object}" for edge in graph.edges]
            lines.append("Use /clear to delete your stored history and learned memories.")
            return "\n".join(lines), "memories"
        if command.startswith("/"):
            return "Unknown command. Use /help to see available commands.", "help"
        if user.display_name and re.search(r"\b(?:what(?:'s| is)|tell me|do you (?:know|remember))\b.*\bmy name\b",
                                          incoming.content or "", re.IGNORECASE):
            return f"Your name is {user.display_name}.", "profile_answer"
        if incoming.content_type == "document":
            return None
        if incoming.content_type != "text" and not incoming.caption:
            return ResponseService().generate_response(UserResponse.model_validate(user), incoming, []), "attachment_ack"
        return None

    @staticmethod
    def _queue(repository: MessageRepository, conversation_id: UUID, chat_id: int,
               body: str, metadata: dict[str, Any]) -> list[OutgoingMessage]:
        outgoing = []
        for chunk in split_text(body):
            row = repository.save_outgoing(conversation_id, chunk, metadata)
            outgoing.append(OutgoingMessage(row.id, chat_id, chunk, metadata["kind"]))
        return outgoing

    def confirm_clear(self, request_id: UUID, telegram_user_id: int, chat_id: int,
                      *, cancel: bool = False) -> list[OutgoingMessage]:
        with self.sessions.begin() as session:
            repository = MessageRepository(session)
            request = repository.get(request_id)
            if request is None:
                raise PermissionError("This confirmation is no longer available")
            conversation = require_owner(session, request.conversation_id, telegram_user_id, chat_id)
            request = session.get(Message, request_id, populate_existing=True)
            if request is None:
                raise PermissionError("This confirmation is no longer available")
            metadata = request.message_metadata
            if metadata.get("kind") != "clear_request" or not metadata.get("active"):
                raise PermissionError("This confirmation is no longer available")
            if metadata.get("expires_at", "") < utcnow().isoformat():
                raise PermissionError("This confirmation has expired; send /clear again")
            if cancel:
                request.message_metadata = {**metadata, "active": False}
                body = "Deletion cancelled. Your Nexus conversation history has been kept."
            else:
                user = UserRepository(session).get(conversation.user_id)
                RegistrationService.clear(user)
                TaskRepository(session).delete_for_conversation(conversation.id)
                MemoryRepository(session).clear(conversation.user_id)
                repository.delete_history(conversation.id)
                body = "Your registration profile, stored history, memories, and scheduled reminders have been deleted. " \
                       "Messages already sent or in transit cannot be recalled."
            conversation.updated_at = utcnow()
            return self._queue(repository, conversation.id, chat_id, body, {"kind": "clear_result"})

    def mark_delivery(self, message_id: UUID, status: str, telegram_message_id: int | None = None,
                      error: str | None = None) -> None:
        with self.sessions.begin() as session:
            MessageRepository(session).update_delivery(message_id, status, telegram_message_id, error)
