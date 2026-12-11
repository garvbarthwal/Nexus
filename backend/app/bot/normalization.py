from datetime import datetime, timezone
from typing import Any

from telebot.types import Message

from app.schemas.message import IncomingMessage

SUPPORTED = {"text", "document", "photo", "audio", "voice", "video", "sticker", "location", "contact"}
CONTEXT_KEYS = (
    "entities", "caption_entities", "forward_origin", "forward_from", "forward_from_chat",
    "forward_from_message_id", "forward_signature", "forward_sender_name", "forward_date",
    "is_automatic_forward", "has_protected_content", "media_group_id", "via_bot", "reply_to_message",
    "external_reply", "quote", "link_preview_options", "edit_date", "message_thread_id",
)


def normalize_message(message: Message) -> IncomingMessage | None:
    if message.chat.type != "private" or message.from_user is None or message.from_user.is_bot:
        return None
    raw = message.json
    kind = message.content_type
    metadata: dict[str, Any] = {"telegram_content_type": kind}
    for key in CONTEXT_KEYS:
        if key in raw:
            if key == "reply_to_message":
                metadata[key] = {"message_id": raw[key].get("message_id")}
            else:
                metadata[key] = raw[key]
    attachment = None
    if kind == "photo":
        metadata["photo_sizes"] = raw.get("photo", [])
        attachment = max(raw.get("photo", []), key=lambda photo: photo.get("width", 0) * photo.get("height", 0), default=None)
    elif kind in {"document", "audio", "voice", "video", "sticker", "animation", "video_note"}:
        attachment = raw.get(kind)
    if attachment:
        metadata["attachment"] = attachment
    if kind in {"location", "contact"}:
        metadata[kind] = raw.get(kind, {})
    if kind not in SUPPORTED:
        metadata["payload"] = {key: value for key, value in raw.items()
                               if key not in {"from", "chat", "message_id", "date", "reply_to_message"}}
    sender = message.from_user
    return IncomingMessage(
        telegram_user_id=sender.id, telegram_chat_id=message.chat.id, telegram_message_id=message.message_id,
        username=sender.username, first_name=sender.first_name, last_name=sender.last_name,
        language_code=sender.language_code, content_type=kind if kind in SUPPORTED else "other",
        content=message.text, caption=message.caption,
        file_id=attachment.get("file_id") if attachment else None,
        file_unique_id=attachment.get("file_unique_id") if attachment else None,
        attachment_metadata=metadata, timestamp=datetime.fromtimestamp(message.date, tz=timezone.utc),
    )
